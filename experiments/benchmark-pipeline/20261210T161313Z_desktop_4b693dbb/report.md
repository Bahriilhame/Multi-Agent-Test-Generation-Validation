# Comparative benchmark protocol: test generation

> Metric version 2.0. Adapted test-generation protocol; not official HumanEval pass@k, MBPP score, or SWE-bench resolution. Coverage line = Coverage.py `percent_statements_covered`; branch = `percent_branches_covered`; `percent_covered` is retained separately as the combined statement+branch ratio. Mutation global and incremental rates use explicit, distinct denominators; a zero incremental denominator is n/a, never substituted with the global score.
> The partial holdout is a deterministic, agent-hidden partition of public official checks. It is not a private or statistically independent oracle and may be known through pretraining. Prompt overlap audit checks exact matches only.
> Each quality/coverage/mutation mean is paired on the same instances for the strategies with valid values for that metric. Failed or unavailable results remain visible per instance and are not imputed.

## Aggregate by benchmark and strategy

| Benchmark | Strategy | Available / selected | Failed | Pytest generated pass % (paired n) | Holdout pass % (paired n) | Lines % (paired n) | Branches % (paired n) | Incremental mutation % (paired n) | Common semantic % (paired n) | Common verdict accepted % | LLM calls | Tokens in/out | Duration s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| humaneval | direct | 1 / 1 | 0 | 100.0 (n=1) | 100.0 (n=1) | 100.0 (n=1) | 100.0 (n=1) | 100.0 (n=1) | 46.0 (n=1) | n/a | 2 | 3376/2450 | 94.66 |
| humaneval | multiagent | 1 / 1 | 0 | 100.0 (n=1) | 100.0 (n=1) | 93.75 (n=1) | 80.0 (n=1) | 100.0 (n=1) | 85.0 (n=1) | 0.0 | 5 | 13715/4801 | 218.96 |
| humaneval | reference | 1 / 1 | 0 | 100.0 (n=1) | 100.0 (n=1) | 75.0 (n=1) | 50.0 (n=1) | None (n=0) | None (n=0) | n/a | 0 | 0/0 | 49.12 |

## Per-instance evidence

| Instance | Strategy | Execution | Common verdict | Common technical / semantic / global | Internal critic (reported) | Generated pass / total · visible / holdout / generated / collected | Lines / branches / combined | Mutation global k/n · incremental k/n (score) | Holdout | Repairs tried / successful | LLM calls total (pipeline/common) · tokens in/out | Retries / wait s | LLM / Docker / mutation / total s | Error phase / reason |
|---|---|---|---|---|---:|---|---|---|---|---|---|---|---|---|
| humaneval/HumanEval/127 | reference | passed | n/a | n/a / n/a / n/a | n/a | 1/1 · 4/4/None/1 | 75.0 / 50.0 / 65.38461538461539 | 2/3 · n/a | True | 0/0 | 0 (0/0) · 0/0 | n/a / n/a | n/a / n/a / 35.812 / 49.119 | — |
| humaneval/HumanEval/127 | direct | passed | uncertain | 100.0 / 46.0 / n/a | n/a | 6/6 · 4/4/6/7 | 100.0 / 100.0 / 100.0 | 3/3 · 1/1 (100.0%) | True | 0/0 | 2 (1/1) · 3376/2450 | 0 / 0.0 | 8.719000000000001 / 11.634 / 73.7 / 94.656 | — |
| humaneval/HumanEval/127 | multiagent | UNCERTAIN | not_accepted | 100.0 / 85.0 / 96.25 | 85.0 | 4/4 · 4/4/0/5 | 93.75 / 80.0 / 88.46153846153847 | 3/3 · 1/1 (100.0%) | True | 1/1 | 5 (4/1) · 13715/4801 | 0 / 0.0 | 77.873 / 27.765 / 94.809 / 218.962 | — |

## Metric version

The machine-readable result embeds `metric_version=2.0`; historical files are never rewritten. Recalculation is possible only where the original `coverage.json`, pytest XML/execution result, mutation result and generated test source were retained. If the raw generated response or token usage was never archived, those values remain unavailable and must not be inferred.
