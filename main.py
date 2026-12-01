
from graph.workflow import build_workflow
from experiments.tracking import new_run
import json
import logging
import shutil
from pathlib import Path

from experiments.tracking import finalize_run

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main():

    workflow = build_workflow()

    run = new_run("checkout", "multiagent", "SmartTest-AI")
    initial_state = {
        "project_path": "src/shop",
        "project_name": "SmartTest-AI",
        "iteration": 0,
        "max_iterations": 2,
        "benchmark": "checkout",
        "mode": "multiagent",
        "run_id": run["run_id"],
        "run_dir": run["run_dir"],
        "run_stage": "coverage",
        "llm_calls": 0,
        "max_llm_calls": 8,
        "timeout_seconds": 120,
        "llm_timeout_seconds": 600,
        "workflow_timeout_seconds": 7200,
        "docker_image": "auto",
    }

    print("\nStarting SmartTest AI...\n")

    try:
        initial_state["run_stage"] = "workflow"
        result = workflow.invoke(initial_state)
        report = result.get("final_report", {})
        final_suite = report.get("final_test_suite")
        if final_suite and Path(final_suite).is_file():
            checkout_suite = Path(run["run_dir"]) / "generated_tests" / "test_generated_checkout.py"
            checkout_suite.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(final_suite, checkout_suite)
        finalize_run({
            "run_id": run["run_id"], "run_dir": run["run_dir"],
            "validation_status": "passed" if report.get("status") == "ACCEPTED" else "failed",
            "run_stage": "completed", "coverage_before": report.get("coverage_before"),
            "coverage_after": report.get("coverage_after"), "branch_coverage_before": report.get("branch_coverage_before"),
            "branch_coverage_after": report.get("branch_coverage_after"), "critic_result": report.get("critic"),
            "generated_test_file": final_suite,
            "generated_test_count": (report.get("critic") or {}).get("test_functions"),
            "test_results": report.get("execution"), "run_error": report.get("error"),
        }, "passed" if report.get("status") == "ACCEPTED" else "failed")
        (Path(run["run_dir"]) / "report.md").write_text(
            "# SmartTest-AI collaborative run\n\n```json\n"
            + json.dumps(report, ensure_ascii=False, indent=2)
            + "\n```\n",
            encoding="utf-8",
        )
    except KeyboardInterrupt:
        initial_state["run_error"] = "Exécution interrompue par l'utilisateur (KeyboardInterrupt)."
        initial_state["run_stage"] = "interrupted"
        finalize_run(initial_state | {"validation_status": "interrupted"}, status="interrupted")
        print(f"\nRun interrompu et enregistré : {run['run_dir']}")
        raise
    except Exception as error:
        initial_state["run_error"] = f"{type(error).__name__}: {error}"
        if type(error).__name__ == "TimeoutError":
            initial_state["run_stage"] = "generation_timeout"
        else:
            initial_state["run_stage"] = "workflow_error"
        finalize_run(initial_state | {"validation_status": "error"}, status="error")
        print(f"\nÉchec enregistré dans : {run['run_dir']}")
        raise

    print("\nWorkflow finished.")

    print(result.get("final_report", result))


if __name__ == "__main__":
    main()
