# SmartTest-AI benchmark pilot: operator guide

This protocol compares the official reference suite, one-shot generation and the existing four-agent LangGraph pipeline. Its results are adapted test-generation measurements, not official HumanEval pass@k, MBPP score or SWE-bench resolution score.

## Frozen seven-instance pilot

The frozen selection is HumanEval/127, /124 and /130; MBPP/16, /453 and /117; and SWE-bench Lite `django__django-13551`. HumanEval and MBPP default to deterministic partial public suites with an evaluator-only holdout. That holdout is public-source material and is not a private or statistically independent oracle. SWE-bench compares generated tests on the buggy checkout and the separate fixed checkout; the official code patch is withheld from agent prompts, and the private oracle worktree is excluded from artifact browsing and exports.

Versioned settings are in `experiments/configs/groq-gpt-oss-120b-pilot-7.json`, with the exact selection in `experiments/configs/groq-gpt-oss-120b-pilot-7-selection.json` and role profiles in `experiments/configs/groq-gpt-oss-120b-agents.json`. The launcher writes dataset fingerprints, exact selected IDs, resolved profiles, retry telemetry, traces, test outputs, metrics and run status to the experiment manifest/artifacts. Resume requires the exact original configuration.

## Desktop use

1. Save the Groq credential in Desktop **Settings** using the operating-system credential store.
2. Open **Benchmarks**. Review dataset availability. A missing local HumanEval/MBPP file is clearly shown; the dry configuration check does not download data. SWE dependency/cache readiness is not inferred by network access.
3. Choose **Configure this pilot**, check the six role profiles and settings, then **Verify configuration**. This performs no LLM request, Docker build or workflow.
4. Click **Launch** to explicitly start the benchmark subprocess. The UI polls persisted task artifacts and real graph events. It allows cancellation and only offers explicit resume when a compatible interrupted/partial manifest exists.
5. Inspect results, logs, generated tests and saved artifacts. Export JSON, CSV, Markdown or ZIP from the Results page.

Only one benchmark or project workflow may use the shared local provider/Docker resources at a time. Instance and strategy errors are saved so the remaining corpus can continue.

## Manual PowerShell launch

From the repository root, configure the API credential through an approved secret-injection mechanism as `SMARTTEST_EXPERIMENT_API_KEY`; do not commit it. The command below uses the frozen list and writes to the same default experiment folder. The run itself is a real remote-model/Docker experiment and is intentionally a manual action:

```powershell
$env:SMARTTEST_LLM_PROVIDER = "openai-compatible"
$env:SMARTTEST_LLM_BASE_URL = "https://api.groq.com/openai/v1"
.\.venv\Scripts\python.exe -m experiments.benchmark_pipeline `
  --benchmarks all `
  --selection-file experiments/configs/groq-gpt-oss-120b-pilot-7-selection.json `
  --strategies reference direct multiagent `
  --model openai/gpt-oss-120b `
  --suite-profile partial `
  --agent-config experiments/configs/groq-gpt-oss-120b-agents.json `
  --docker-image auto `
  --swe-environment official `
  --swe-split test `
  --iterations 2 `
  --llm-budget 6 `
  --generation-tokens 750 `
  --timeout 180 `
  --min-quality 70 `
  --seed 42 `
  --output-dir experiments/benchmark-pipeline
```

For a reproducible five-instance SWE-bench Lite sample, select **SWE-bench · 5 draws, seed 42** in Desktop (or use `--benchmarks swebench --limit 5 --seed 42` with the same strategies/model/profile and official environment flags). The manifest records the selected IDs and dataset fingerprint; comparing runs requires matching both.

The desktop application is started from `desktop` with `npm run start`. The benchmark commands above are not run by this guide or by automated tests.
