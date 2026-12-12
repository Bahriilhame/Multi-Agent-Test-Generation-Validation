"""Generic project inspection entry point.

Usage: python platform_cli.py inspect PATH [--output report.json]
"""

import argparse
import hashlib
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from adapters import detect_project
from adapters.input_sources import materialize_source
from config.settings import (
    BASE_DIR,
    DOCKER_TIMEOUT_SECONDS,
    MAX_ITERATIONS,
    MIN_RELEVANCE_SCORE,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect a project for SmartTest-AI adapter support")
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="detect languages, tests, configuration and adapter support")
    inspect.add_argument("path", type=Path)
    inspect.add_argument("--output", type=Path)
    run = sub.add_parser("run", help="run the generic Python agent workflow in Docker")
    run.add_argument("source", nargs="?", help="directory, .zip archive, or HTTPS/SSH Git URL")
    run.add_argument("--model", help="Ollama model name (defaults to OLLAMA_MODEL / qwen2.5-coder:7b)")
    run.add_argument("--iterations", type=int, default=MAX_ITERATIONS)
    run.add_argument("--repair-attempts", type=int, default=2, help="Maximum same-iteration critic-to-generator repair cycles (default: 2)")
    run.add_argument("--min-quality", type=float, default=MIN_RELEVANCE_SCORE)
    run.add_argument("--timeout", type=int, default=DOCKER_TIMEOUT_SECONDS)
    run.add_argument("--llm-timeout", type=int, default=600, help="Maximum seconds per Ollama generation/critic call (default: 600)")
    run.add_argument("--workflow-timeout", type=int, help="Maximum total seconds for analysis, all iterations and final review (default: calculated from iteration/per-call limits)")
    run.add_argument("--docker-image", default=os.getenv("SMARTTEST_DOCKER_IMAGE", "auto"), help="Use auto to build a cached test image from project dependencies, or supply a prebuilt image")
    run.add_argument("--task-statement", type=Path, help="Optional UTF-8 file containing an issue description or task context")
    run.add_argument("--agent-config", type=Path, help="Optional JSON object containing independent per-agent runtime/prompt profiles")
    run.add_argument("--mutation-testing", action="store_true", help="Run bounded, isolated AST mutation checks after candidate tests pass")
    run.add_argument("--max-mutants", type=int, default=20, help="Maximum source mutations to test when --mutation-testing is enabled (1-100)")
    run.add_argument("--run-id", help=argparse.SUPPRESS)
    run.add_argument("--resume-run", help="Resume an interrupted run from its SQLite LangGraph checkpoint")
    args = parser.parse_args()
    if args.command == "inspect":
        report = detect_project(args.path).to_dict()
        rendered = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return 0 if report["supported"] else 2

    if args.iterations < 1 or args.iterations > 5:
        parser.error("--iterations must be between 1 and 5")
    if args.repair_attempts < 0 or args.repair_attempts > 5:
        parser.error("--repair-attempts must be between 0 and 5")
    if args.timeout < 1:
        parser.error("--timeout must be a positive number")
    if args.max_mutants < 1 or args.max_mutants > 100:
        parser.error("--max-mutants must be between 1 and 100")
    if args.llm_timeout < 10:
        parser.error("--llm-timeout must be at least 10 seconds")
    if args.workflow_timeout is not None and args.workflow_timeout < 60:
        parser.error("--workflow-timeout must be at least 60 seconds")
    args.workflow_timeout = args.workflow_timeout or max(900, args.iterations * ((4 + 4 * args.repair_attempts) * args.llm_timeout + args.timeout) + 2 * args.timeout + 900)
    if args.run_id and (not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", args.run_id) or args.run_id in {".", ".."}):
        parser.error("--run-id contains invalid characters")
    if args.resume_run and (not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", args.resume_run) or args.resume_run in {".", ".."}):
        parser.error("--resume-run contains invalid characters")
    if args.resume_run and args.source:
        parser.error("Do not pass SOURCE with --resume-run; the saved project snapshot is resumed.")
    if not args.resume_run and not args.source:
        parser.error("SOURCE is required unless --resume-run is used.")
    if args.model:
        os.environ["OLLAMA_MODEL"] = args.model
    agent_profiles = {}
    if args.agent_config:
        try:
            agent_profiles = json.loads(args.agent_config.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            parser.error(f"Could not read --agent-config JSON: {error}")
        allowed_roles = {"analyst", "analyst_repair", "generator", "generator_repair", "critic", "critic_json_repair"}
        allowed_fields = {"provider", "model", "base_url", "api_key_env", "api_key_ref", "temperature", "top_p", "reasoning_effort", "timeout_seconds", "num_ctx", "num_thread", "keep_alive", "max_output_tokens", "max_prompt_chars", "source_chars", "task_chars", "tests_chars", "execution_chars", "intelligence_chars", "history_chars", "prompt_suffix", "prompt_file"}
        if not isinstance(agent_profiles, dict) or set(agent_profiles) - allowed_roles:
            parser.error("--agent-config must be an object keyed by supported agent roles")
        for role, profile in agent_profiles.items():
            if not isinstance(profile, dict) or set(profile) - allowed_fields:
                parser.error(f"Invalid profile or unsupported key for agent {role!r}")
            try:
                from tools.agent_runtime import agent_profile
                agent_profile(role, {"agent_profiles": agent_profiles})
            except (TypeError, ValueError) as error:
                parser.error(f"Invalid configuration for agent {role!r}: {error}")
    if args.resume_run:
        matches = list((BASE_DIR / "experiments" / "projects").glob(f"*/{args.resume_run}"))
        if len(matches) != 1:
            parser.error(f"Could not uniquely locate interrupted run {args.resume_run!r}.")
        run_dir = matches[0]
        if not (run_dir / "workflow.sqlite").is_file():
            parser.error("This run has no SQLite checkpoint and cannot be resumed.")
        if (run_dir / "report.json").exists():
            parser.error("This run already has a final report and cannot be resumed.")
        safe_name = run_dir.parent.name
        run_id = args.resume_run
        started_at = None
    else:
        source_key = Path(args.source).stem if not args.source.startswith(("https://", "ssh://", "git@")) else args.source.rsplit("/", 1)[-1].removesuffix(".git")
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_key).strip("._")[:60] or "project"
        run_id = args.run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
        run_dir = BASE_DIR / "experiments" / "projects" / safe_name / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        started_at = datetime.now(UTC).isoformat()
    workflow_started = time.perf_counter()
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver

        from graph.generic_workflow import build_generic_workflow
        checkpoint_connection = str(run_dir / "workflow.sqlite")
        with SqliteSaver.from_conn_string(checkpoint_connection) as checkpointer:
            checkpointer.setup()
            workflow = build_generic_workflow(checkpointer=checkpointer)
            config = {"configurable": {"thread_id": run_id}}
            if args.resume_run:
                snapshot = workflow.get_state(config)
                if not snapshot or not snapshot.values:
                    parser.error("No resumable LangGraph state exists for this run.")
                saved_values = snapshot.values
                source_root = Path(saved_values.get("project_path", "")).resolve()
                if not source_root.is_dir():
                    parser.error("The saved project snapshot is missing; refusing to resume against another project.")
                inspected = detect_project(source_root).to_dict()
                digest = hashlib.sha256()
                for relative in sorted(set(inspected["source_files"] + inspected["test_files"] + inspected["config_files"])):
                    path = source_root / relative
                    if path.is_file():
                        digest.update(relative.encode("utf-8"))
                        digest.update(b"\0")
                        digest.update(path.read_bytes())
                        digest.update(b"\0")
                expected_fingerprint = saved_values.get("project_fingerprint_sha256")
                if expected_fingerprint and digest.hexdigest() != expected_fingerprint:
                    parser.error("The saved project snapshot changed since the checkpoint; refusing to resume with altered inputs.")
                workflow.update_state(config, {"workflow_started_at": datetime.now(UTC).isoformat(), "workflow_session_completed_seconds": 0.0})
                state = workflow.invoke(None, config)
                started_at = state.get("run_started_at", datetime.now(UTC).isoformat())
                source_kind = state.get("source_kind", "resume")
            else:
                source_root, source_kind = materialize_source(args.source, run_dir / "source")
                inspected = detect_project(source_root).to_dict()
                digest = hashlib.sha256()
                for relative in sorted(set(inspected["source_files"] + inspected["test_files"] + inspected["config_files"])):
                    path = source_root / relative
                    if path.is_file():
                        digest.update(relative.encode("utf-8"))
                        digest.update(b"\0")
                        digest.update(path.read_bytes())
                        digest.update(b"\0")
                task_context = args.task_statement.read_text(encoding="utf-8") if args.task_statement else ""
                initial_state = {
                    "project_path": str(source_root), "project_name": safe_name, "run_id": run_id,
                    "run_dir": str(run_dir), "iteration": 0, "max_iterations": args.iterations,
                    "max_repair_attempts": args.repair_attempts,
                    "mutation_testing": args.mutation_testing, "max_mutants": args.max_mutants,
                    "min_quality_score": args.min_quality, "min_semantic_score": args.min_quality,
                    "timeout_seconds": args.timeout,
                    "llm_timeout_seconds": args.llm_timeout, "workflow_timeout_seconds": args.workflow_timeout,
                    "workflow_elapsed_seconds": 0.0, "workflow_started_at": datetime.now(UTC).isoformat(),
                    "workflow_session_completed_seconds": 0.0,
                    "run_started_at": started_at, "project_fingerprint_sha256": digest.hexdigest(),
                    "require_test_type_markers": True, "llm_calls": 0,
                    "max_llm_calls": max(8, args.iterations * (4 + 4 * args.repair_attempts)),
                    "docker_image": args.docker_image, "source_kind": source_kind, "errors": [], "task_context": task_context,
                    "agent_profiles": agent_profiles,
                }
                state = workflow.invoke(initial_state, config)
        report = state.get("final_report", {})
        session_duration = time.perf_counter() - workflow_started
        report.setdefault("timings", {})["workflow_wall_seconds"] = round(
            float(state.get("workflow_elapsed_seconds", 0.0))
            + max(0.0, session_duration - float(state.get("workflow_session_completed_seconds", 0.0))), 3
        )
        report["source_kind"] = source_kind
        report["model"] = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
        report["created_at"] = started_at
        report["finished_at"] = datetime.now(UTC).isoformat()
        report["project_fingerprint_sha256"] = digest.hexdigest()
        (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (run_dir / "report.md").write_text("# SmartTest-AI generic run\n\n" + "```json\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n```\n", encoding="utf-8")
        print(json.dumps({
            "run_id": run_id, "run_dir": str(run_dir), "status": report.get("status"),
            "outcome": report.get("outcome"), "candidate_evaluated": report.get("candidate_evaluated"),
            "coverage_before": report.get("coverage_before"), "coverage_after": report.get("coverage_after"),
            "problem_summary": report.get("problem_summary"), "stop_reason": report.get("stop_reason"),
            "duration_seconds": report.get("timings", {}).get("workflow_wall_seconds"),
            "llm_calls": report.get("llm_calls"),
            "critic": report.get("critic"),
        }, ensure_ascii=False, indent=2))
        return 1 if report.get("status") in {"ERROR", "TIMEOUT"} else 0
    except Exception as error:
        (run_dir / "error.txt").write_text(f"{type(error).__name__}: {error}\n", encoding="utf-8")
        raise


if __name__ == "__main__":
    raise SystemExit(main())
