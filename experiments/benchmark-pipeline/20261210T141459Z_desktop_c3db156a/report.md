# Comparative benchmark protocol: test generation

> Metric version 2.0. Adapted test-generation protocol; not official HumanEval pass@k, MBPP score, or SWE-bench resolution. Coverage line = Coverage.py `percent_statements_covered`; branch = `percent_branches_covered`; `percent_covered` is retained separately as the combined statement+branch ratio. Mutation global and incremental rates use explicit, distinct denominators; a zero incremental denominator is n/a, never substituted with the global score.
> The partial holdout is a deterministic, agent-hidden partition of public official checks. It is not a private or statistically independent oracle and may be known through pretraining. Prompt overlap audit checks exact matches only.
> Each quality/coverage/mutation mean is paired on the same instances for the strategies with valid values for that metric. Failed or unavailable results remain visible per instance and are not imputed.

## Aggregate by benchmark and strategy

| Benchmark | Strategy | Available / selected | Failed | Pytest generated pass % (paired n) | Holdout pass % (paired n) | Lines % (paired n) | Branches % (paired n) | Incremental mutation % (paired n) | Common semantic % (paired n) | Common verdict accepted % | LLM calls | Tokens in/out | Duration s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| humaneval | direct | 1 / 1 | 0 | 100.0 (n=1) | 0.0 (n=1) | 93.75 (n=1) | 90.0 (n=1) | None (n=0) | 65.0 (n=1) | n/a | 2 | 3370/2163 | 34.68 |
| humaneval | multiagent | 1 / 1 | 0 | None (n=0) | 0.0 (n=1) | None (n=0) | None (n=0) | None (n=0) | 73.0 (n=1) | n/a | 7 | 19367/7033 | 265.07 |
| humaneval | reference | 1 / 1 | 0 | 100.0 (n=1) | 0.0 (n=1) | 75.0 (n=1) | 50.0 (n=1) | None (n=0) | None (n=0) | n/a | 0 | 0/0 | 20.65 |

## Per-instance evidence

| Instance | Strategy | Execution | Common verdict | Common technical / semantic / global | Internal critic (reported) | Generated pass / total · visible / holdout / generated / collected | Lines / branches / combined | Mutation global k/n · incremental k/n (score) | Holdout | Repairs tried / successful | LLM calls total (pipeline/common) · tokens in/out | Retries / wait s | LLM / Docker / mutation / total s | Error phase / reason |
|---|---|---|---|---|---:|---|---|---|---|---|---|---|---|---|
| humaneval/HumanEval/127 | reference | passed | n/a | n/a / n/a / n/a | n/a | 1/1 · 4/4/None/1 | 75.0 / 50.0 / 65.38461538461539 | 0/0 · n/a | False | 0/0 | 0 (0/0) · 0/0 | n/a / n/a | n/a / n/a / 13.022 / 20.65 | — |
| humaneval/HumanEval/127 | direct | passed | uncertain | 100.0 / 65.0 / n/a | n/a | 6/6 · 4/4/6/7 | 93.75 / 90.0 / 92.3076923076923 | 0/0 · n/a | False | 0/0 | 2 (1/1) · 3370/2163 | 0 / 0.0 | 6.677 / 4.302 / 23.351 / 34.683 | — |
| humaneval/HumanEval/127 | multiagent | REJECTED | not_accepted | 49.0 / 73.0 / n/a | 44.5 | 0/0 · 4/4/0/0 | None / None / None | 0/0 · n/a | False | 0/0 | 7 (6/1) · 19367/7033 | 0 / 0.0 | 249.946 / 7.155 / n/a / 265.066 | — |

## Metric version

The machine-readable result embeds `metric_version=2.0`; historical files are never rewritten. Recalculation is possible only where the original `coverage.json`, pytest XML/execution result, mutation result and generated test source were retained. If the raw generated response or token usage was never archived, those values remain unavailable and must not be inferred.
