"""Re-run only the semantic critic on saved MBPP outputs, preserving original scores."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from agents.critic_agent import CRITIC_VERSION, analyze_test_execution, review_generated_tests
from config.settings import BASE_DIR
from experiments.tracking import save_json


def review_run(run_id: str, task_id: int | None = None, critic_mode: str = "deterministic") -> int:
    run_dir = BASE_DIR / "experiments" / "mbpp" / run_id
    metadata_path = run_dir / "metadata.json"
    results_path = run_dir / "benchmark_results.json"
    if not metadata_path.is_file() or not results_path.is_file():
        raise FileNotFoundError(f"Run MBPP introuvable ou incomplet : {run_dir}")

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("benchmark") != "mbpp":
        raise ValueError(f"Le run {run_id} n'est pas un run MBPP.")
    summary = json.loads(results_path.read_text(encoding="utf-8"))
    selected = [
        task for task in summary.get("tasks", [])
        if task_id is None or int(task["task_id"]) == task_id
    ]
    if not selected:
        raise ValueError(f"Aucune tâche sélectionnée dans le run {run_id}.")

    reviewed = 0
    for task in selected:
        task_number = int(task["task_id"])
        task_dir = run_dir / "tasks" / f"MBPP_{task_number}"
        execution = (task.get("multiagent") or {}).get("execution")
        generated_path = task_dir / "generated_tests.py"
        app_dir = task_dir / "multiagent" / "app"
        reference_path = app_dir / "tests" / "test_reference.py"
        solution_path = app_dir / "solution.py"
        if not execution or not all(path.is_file() for path in (generated_path, reference_path, solution_path)):
            print(f"MBPP/{task_number}: artefacts incomplets, ignorée")
            continue

        solution = solution_path.read_text(encoding="utf-8")
        generated = generated_path.read_text(encoding="utf-8")
        generated_count = int((task.get("multiagent") or {}).get("generated_test_count", 0))
        if critic_mode == "llm":
            version = CRITIC_VERSION
            output_path = task_dir / f"critic_response_{version}.txt"
            try:
                result = review_generated_tests(
                    task["prompt"], solution, reference_path.read_text(encoding="utf-8"),
                    generated, execution, generated_count, output_path,
                )
            except Exception as error:
                result = analyze_test_execution(solution, generated, execution, generated_count)
                result.update({
                    "status": "llm_review_error_objective_fallback",
                    "version": version,
                    "method": "analyse AST + constats pytest; revue Ollama indisponible",
                    "semantic_review_error": f"{type(error).__name__}: {error}",
                })
        else:
            version = "objective-analysis-v1"
            result = analyze_test_execution(solution, generated, execution, generated_count)
            result.update({"status": "deterministic_review", "version": version, "method": "analyse AST + constats pytest"})
        sidecar = {
            "run_id": run_id,
            "task_id": task_number,
            "critic_version": version,
            "critic": result,
            "preserves_original_run_score": True,
        }
        save_json(task_dir / f"critic_result_{version}.json", sidecar)
        reviewed += 1
        if critic_mode == "llm":
            if result.get("semantic_score") is not None:
                print(
                    f"MBPP/{task_number}: semantic={result['semantic_score']}/100, "
                    f"combined={result['score']}/100, pytest-failures-recognized="
                    f"{result['failure_acknowledgement_rate_percent']}%, "
                    f"objective_findings={len(result.get('objective_findings', []))}"
                )
            else:
                print(
                    f"MBPP/{task_number}: LLM review fallback "
                    f"({result.get('semantic_review_error', 'no semantic score')}), "
                    f"objective_findings={len(result.get('objective_findings', []))}"
                )
        else:
            print(f"MBPP/{task_number}: pytest pass-rate={result['execution_pass_rate_percent']}%, objective_findings={len(result['objective_findings'])}")

    print(f"Revue {critic_mode} enregistrée pour {reviewed} tâche(s) sous {run_dir}")
    return 0 if reviewed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="Identifiant d'un run sous experiments/mbpp/.")
    parser.add_argument("--task-id", type=int, help="Ne revoir qu'une tâche MBPP du run.")
    parser.add_argument("--critic-mode", choices=("deterministic", "llm"), default="deterministic", help="Analyse AST+pytest immédiate ou nouvel appel au Critique Ollama.")
    args = parser.parse_args()
    return review_run(args.run_id, args.task_id, args.critic_mode)


if __name__ == "__main__":
    raise SystemExit(main())
