# Architecture SmartTest-AI

## Two workflows

`python main.py` remains the initial checkout demonstration. `platform_cli.py run SOURCE` invokes the project-generic LangGraph workflow. The latter uses these nodes:

Each generic run stores LangGraph checkpoints in `workflow.sqlite` under its run directory. If the process is interrupted before a final report is written, resume from the saved project snapshot with `python platform_cli.py run --resume-run RUN_ID`. Resume checks the project fingerprint and continues from the last committed graph step; it does not rerun completed agents. Completed runs and modified snapshots are refused.

```text
analyze/detect/coverage → generator → isolated validation → relevance critic
                                      ↑                         │
                                      └──── bounded retry ──────┘
                                                  ↓
                                               finalize
```

The graph state carries the resolved project information, chosen adapter, source and test context, line and branch coverage, generated tests, Docker results, critic evidence, iteration count, errors and acceptance decision. Each run records `events.jsonl`, logs, generated tests, coverage JSON and a final JSON/Markdown report.

## Adapters

`inspect_project()` performs a language-neutral inventory and ranks the primary language from application source files, not test helpers. `ProjectAdapter` implementations register a runner, coverage tool, environment and whether they implement the current multi-agent contracts. `detect_project()` resolves that inventory through `AdapterRegistry`; detection of a language or test framework alone never marks a project executable. At present the only generic-workflow adapter is `PythonAdapter` (Python, pytest, coverage.py, Docker). JavaScript, TypeScript, Java, Go, Rust and other detected ecosystems are reported with their likely test tools and an explicit “no tests run” limitation until a matching agent prompt, validator, runner, result parser and environment are registered. The graph refuses adapters that do not declare the generic workflow contract instead of sending their files to pytest. The registry is an extension boundary, not proof that every adapter can be plugged in by setting a flag: the graph's current analysis and generation contracts still use Python AST and pytest-specific prompts/parsers, so a new ecosystem needs integration in those nodes as well as its adapter.

The Python runner stages a disposable source copy and a separately generated test module. It omits Git metadata, virtual environments, common secret files and links. It measures application coverage while omitting test files. The default workflow builds a cached project image from `requirements*.txt`, static dependencies in `pyproject.toml`, and inferred third-party imports. The build context contains dependency manifests only, and dependency installation runs as the unprivileged `tester` user. Tests then run in the offline constrained container. Local/editable dependencies and unsupported build backends can still require a prebuilt image supplied with `--docker-image`.

## Four agents

1. **Coverage analyst:** project discovery, existing-test discovery, baseline pytest/coverage in Docker, missing lines/branches/functions and a priority ordering.
2. **Test generator:** Ollama prompt using source, uncovered details, existing tests, task context and prior critique; validates Python syntax, pytest functions and disallowed imports/process calls before saving into a unique run directory.
3. **Validation executor:** constrained Docker runner, offline network, read-only root and project mount, dropped Linux capabilities except `SETUID`/`SETGID` needed to drop to the unprivileged `tester` account, `no-new-privileges`, process/memory/CPU limits, timeout, 256 MiB noexec result tmpfs, bounded allow-listed file export and container cleanup. A minimal root supervisor keeps the tmpfs alive only long enough to read reports; generated tests run as `tester`.
4. **Relevance critic:** deterministic assertion/execution/coverage checks combined with an Ollama semantic review. It rejects failed tests, a combined quality score under threshold, a semantic score below 50/100, missing semantic review or a coverage regression. The semantic floor prevents a high execution heuristic from masking a weak relevance review. Only validated high-severity contract uncertainty is routed to the Analyst; free-form recommendations contradicted by source/test evidence remain in the audit response and are not sent as agent instructions. The graph retries named critic findings through a configurable same-iteration repair bound (`--repair-attempts`, default 2, maximum 5) and a configurable outer iteration cap. Pytest passing alone does not clear a semantic finding; the critic must also stop reporting it.

The critic score is a review aid, not a proof of assertion strength. Optional generic mutation analysis is available with `--mutation-testing --max-mutants N`; it runs bounded AST operator/literal changes on disposable project copies and sends survivor details to the critic. The checkout mutmut experiment remains a separate protocol.

## Isolation boundary

Project dependencies are installed into a dedicated Docker image during image construction; this build currently needs network access and has no explicit CPU/memory caps, and package hooks execute code as the unprivileged image user. This is a remaining hardening gap. Project Python and generated tests execute only inside Docker. The host process reads source text and invokes Docker CLI, but does not import or run project modules. The test container receives no network, Docker socket, host environment variables or writable project mount. Its results are held in a size-bounded tmpfs and only allow-listed regular files are exported. Docker still relies on its daemon and host kernel; a Docker escape remains a platform risk.

ZIP extraction checks for traversal, symlinks, file-count limits and a 1 GB uncompressed size cap. Git sources are cloned without submodules; their files are staged with the same link and secret exclusions.

## Benchmarks

- **HumanEval:** official task data, generated pytest tests on reference solutions; this is not official solution-generation pass@k.
- **MBPP:** sanitized test split and reference tests; run artifacts explicitly label the protocol and are not conflated with HumanEval.
- **SWE-bench Lite:** task prep excludes gold patches from prompts. `run-tests` evaluates generated tests on the base revision. `official-eval` delegates real patch predictions to the upstream harness and reports the official resolution protocol separately. A test-generation score is never labeled as an SWE-bench resolved score.

The adapters are not a controlled baseline / single-agent / multi-agent comparison. HumanEval and MBPP baseline-only modes validate reference suites; their multi-agent modes measure generated tests under a different protocol. Do not compare those scores as if they shared generation budgets or execution conditions.

Benchmark datasets and artifacts remain reproducible per-run, with task IDs, seeds, versions/hashes when supplied by the adapter, model configuration, test output and coverage reports.
