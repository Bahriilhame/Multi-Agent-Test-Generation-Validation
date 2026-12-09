# Controlled pipeline comparison — 2026-12-09

## Controls

- Project: `demos/python_functions`; baseline runtime snapshots were byte-compared and are identical (source, tests, pytest config; SHA-256 `523a4f62df4762a6c940e9f345cb94bd0db15f5f37706a22a0adb6951dde8ddc`).
- Model: `qwen2.5-coder:7b`; Docker runner: `smarttest-project:fefe9d129a46e640`.
- Identical options: one iteration, zero repair attempts, pytest timeout 120 s, LLM timeout 600 s, global budget 2400 s, score threshold 70, LLM call budget 8.
- Historical reports retain inconsistent stored project fingerprints, so the snapshot was independently byte-compared and re-hashed; no report or historical outcome was rewritten.

## Results

| Measure | Before (`20261209T025502Z_7a4278d5`) | After (`agentic-after-critic-resume-20261209`) |
|---|---:|---:|
| Run status | PARTIAL | REJECTED |
| Duration | 1121.973 s | 1339.181 s |
| Generated tests passing / failing | 2 / 0 | 3 / 0 |
| Line coverage before → after | 83.33% → 83.33% | 83.33% → 100% |
| Branch coverage before → after | 75% → 75% | 75% → 100% |
| Critic heuristic / semantic | 100 / unavailable | 93.33 / 25 |
| LLM calls | 5 | 6 |
| Prompt / output tokens | 9778 / 1875 | 12676 / 1842 |
| Mutation testing in workflow | not run | not run |

The after run gained one passing generated test and full line/branch coverage, but it was correctly not reported as accepted: its semantic score was below the unchanged 50-point gate. It took 217.208 seconds longer (+19.36%). Ollama reported CPU-only execution. Both settings used zero repair attempts, so this comparison does not measure an autonomous repair loop.

## Critic regression replay

The after-run Critic response claimed `test_smarttest_clamp_branch_1` did not cover the invalid bound case. The actual generated test uses `pytest.raises(ValueError)` for `clamp(value=0, lower=1, upper=0)`; the source condition `lower > upper` directly raises `ValueError`, and JUnit records the named test as passed. Replaying the exact saved Critic response, generated suite, source, and Docker JUnit against the corrected validator yields: no grounded issue, one deterministically refuted claim, `assessment_status=uncertain`, `accepted=false`, no repair target, and human review required.

## Other execution evidence

- Earlier Docker mutation check: 2 mutants executed, 2 killed (100%); separate evidence at `experiments/projects/python_functions/20261209T035043Z_c3ce7ac8/verification-mutation/mutation_results.json`. This is not a matched before/after comparison.
- Desktop HITL real Ollama/Docker path used a disposable copy of the analyzed source: manual edit, Docker preview, individual revalidation, Accept, grouped candidate validation, Apply, then Docker verification passed 4/4. The backend regression preserves pre-existing target-file contents when adding the accepted test.
- Automated verification: 192 Python/backend tests passed; 16 frontend tests passed; frontend production build passed; `git diff --check` passed (Git emitted only configured LF→CRLF notices).

## Limits

This is a controlled run on one small Python project, not corpus-wide generalization evidence. The quality gate remains unsatisfied in the real after run. A full real autonomous repair loop was not tested in this comparison, and mutation testing was not run for either matched candidate. CPU-only Qwen latency and JSON repair cost remain substantial.
