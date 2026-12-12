"""Bounded LangGraph loop for arbitrary supported local projects."""

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from agents.generic_pipeline import (
    analyze_node,
    critic_node,
    execute_node,
    finalize_node,
    generate_node,
    plan_node,
)
from graph.state import TestingState
from tools.agent_contracts import AgentTrace


def _safe(node):
    def wrapped(state):
        node_name = node.__name__.removesuffix("_node")
        node_name = {"generate": "generator", "execute": "validation", "plan": "analyst"}.get(node_name, node_name)
        event = {"timestamp": datetime.now(UTC).isoformat(), "node": node_name, "status": "started", "iteration": state.get("iteration", 0), "repair_attempt": state.get("repair_attempt", 0)}
        run_dir = state.get("run_dir")
        if run_dir:
            folder = Path(run_dir)
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        try:
            if node_name != "finalize":
                started = state.get("workflow_started_at")
                budget = state.get("workflow_timeout_seconds")
                if started and budget:
                    elapsed = (
                        float(state.get("workflow_elapsed_seconds", 0.0))
                        - float(state.get("workflow_session_completed_seconds", 0.0))
                        + (datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds()
                    )
                    if elapsed >= float(budget):
                        raise TimeoutError(f"Global workflow timeout exceeded ({int(elapsed)}s / {int(budget)}s).")
            node_started = time.perf_counter()
            result = node(state)
            event["duration_seconds"] = round(time.perf_counter() - node_started, 3)
            result["workflow_elapsed_seconds"] = round(float(state.get("workflow_elapsed_seconds", 0.0)) + event["duration_seconds"], 3)
            result["workflow_session_completed_seconds"] = round(float(state.get("workflow_session_completed_seconds", 0.0)) + event["duration_seconds"], 3)
            trace = result.get("agent_trace")
            if trace:
                trace["repair_attempt"] = int(state.get("repair_attempt", 0))
                validated = AgentTrace.model_validate(trace) if hasattr(AgentTrace, "model_validate") else AgentTrace.parse_obj(trace)
                trace = validated.model_dump(mode="json") if hasattr(validated, "model_dump") else validated.dict()
                result["agent_trace"] = trace
                result["agent_traces"] = [*state.get("agent_traces", []), trace]
                event.update({
                    "role": trace["role"], "inputs": trace["inputs"], "tools_used": trace["tools_used"],
                    "actions": trace["actions"], "output_summary": trace["output_summary"], "messages": trace["messages"],
                    "detail": json.dumps(trace["output_summary"], ensure_ascii=False)[:700],
                })
                if run_dir:
                    with (Path(run_dir) / "agent_traces.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(trace, ensure_ascii=False) + "\n")
            node_status = ("suspended" if result.get("provider_suspension") else
                           "failed" if result.get("run_error") else
                           "partial" if trace and trace.get("status") == "partial" else "completed")
            if result.get("provider_suspension"):
                event["provider_suspension"] = result["provider_suspension"]
            event.update({"timestamp": datetime.now(UTC).isoformat(), "status": node_status})
            if run_dir:
                with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            return result
        except Exception as error:  # noqa: BLE001 - each node failure is recorded and routed to finalize.
            message = f"{type(error).__name__}: {error}"
            category = getattr(error, "category", None)
            phase = getattr(error, "phase", None)
            event.update({"timestamp": datetime.now(UTC).isoformat(), "status": "failed", "error": message,
                          "error_category": category, "failure_phase": phase,
                          "duration_seconds": round(time.perf_counter() - node_started, 3) if "node_started" in locals() else 0.0})
            if run_dir:
                with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            quota_kind = getattr(error, "quota_kind", None)
            retry_after = getattr(error, "retry_after", None)
            blocker = ({"category": category, "phase": phase, "retryable": bool(getattr(error, "retryable", False)), "message": str(error)[:6000]}
                       if category or phase else None)
            if blocker and quota_kind:
                blocker["quota_kind"] = quota_kind
            if blocker and retry_after is not None:
                blocker["retry_after_seconds"] = retry_after
            suspension = ({"kind": quota_kind, "retry_after_seconds": retry_after,
                           "reason": str(error)[:1200], "phase": phase or node_name}
                          if category == "provider_quota_exhausted" and quota_kind == "TPD" else None)
            if suspension:
                event["provider_suspension"] = suspension
            state_update = getattr(error, "state_update", {})
            if not isinstance(state_update, dict):
                state_update = {}
            return {**state_update, "run_error": message, "run_blocker": blocker, "provider_suspension": suspension,
                    "errors": [*state.get("errors", []), message], "stage": "error"}
    return wrapped


def _after(state):
    # Full baseline coverage is not a reason to skip the generated-test
    # execution/critic/repair cycle. It only satisfies the coverage objective.
    if state.get("run_error"):
        return "finalize"
    baseline = state.get("baseline_results") or {}
    blocked = baseline.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error"}
    existing_files = int(baseline.get("project_test_files_detected", 0) or 0)
    blocked = blocked or (baseline.get("execution_status") == "no_tests_collected" and existing_files > 0)
    if blocked:
        _record_stop_reason(
            state, baseline.get("execution_status", "baseline_collection_error"),
            "The baseline could not produce reliable pytest evidence although existing test modules are present; stopped before Analyst/Generator/Critic LLM calls.",
        )
        return "finalize"
    return "generator"


def _after_analyst(state):
    if state.get("run_error"):
        return "finalize"
    if state.get("analyst_no_actionable_work"):
        _record_stop_reason(state, "no_actionable_objective",
                            "The last executed candidate has no uncovered line/branch, grounded repair target, or distinct measurable scenario; preserved the best candidate without another generation.")
        return "finalize"
    return "generator"


def _after_generation(state):
    if state.get("run_error"):
        return "finalize"
    if state.get("candidate_repeated"):
        _record_stop_reason(state, "duplicate_candidate_no_improvement", "Generator returned a suite already executed; its prior pytest and critic results are reused, so Docker is not rerun.")
        run_dir = state.get("run_dir")
        if run_dir:
            with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"timestamp": datetime.now(UTC).isoformat(), "node": "candidate_guard", "status": "completed",
                                         "iteration": int(state.get("iteration", 0)), "detail": "Duplicate candidate; reusing prior execution result"}, ensure_ascii=False) + "\n")
        return "finalize"
    return "critic" if state.get("generation_error") else "validation"


def _retry_or_finish(state):
    if (state.get("provider_suspension") or state.get("run_error") or state.get("accepted") or state.get("stagnated")):
        return "finalize"
    execution = state.get("execution_result") or {}
    if execution.get("execution_status") in {"environment_error", "timeout", "runner_error"}:
        repairable = set(execution.get("repairable_generated_failures", []))
        candidate_only_blocker = (
            bool(repairable)
            and not execution.get("environment_errors")
            and execution.get("runner_failure_category") not in {"environment_configuration", "docker_bind_mount_io"}
        )
        if not candidate_only_blocker:
            _record_stop_reason(state, execution.get("execution_status"), "Pytest did not produce reliable behavioral evidence because the Docker runner or environment failed.")
            return "finalize"
    if (execution.get("execution_status") == "collection_error"
            and not execution.get("repairable_generated_collection")):
        _record_stop_reason(state, "collection_error", "Pytest collection failed without a confirmed error isolated to the generated module; no LLM repair is justified.")
        return "finalize"
    if execution.get("execution_status") == "no_tests_collected":
        _record_stop_reason(state, "no_tests_collected", "Pytest collected no tests; no repair is routed without a concrete generated-test collection error or execution proof.")
        return "finalize"
    max_calls = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
    has_generator_work = bool(
        state.get("actionable_generator_targets")
        or state.get("critic_repair_targets")
        or state.get("mutation_repair_targets")
        or (state.get("execution_result") or {}).get("repairable_generated_failures")
        or (state.get("execution_result") or {}).get("generation_errors")
        or state.get("regression_detection_missing")
    )
    if has_generator_work:
        result = state.get("execution_result") or {}
        unrepairable = set(result.get("unrepairable_generated_tests", []))
        actionable = (set(state.get("actionable_generator_targets", []))
                      | set(state.get("critic_repair_targets", []))
                      | set(result.get("repairable_generated_failures", [])))
        generated_failed = set(result.get("generated_failed_tests", []))
        if generated_failed and generated_failed.issubset(unrepairable) and not result.get("generation_errors") and result.get("execution_status") != "collection_error":
            has_generator_work = False
            _record_stop_reason(state, "source_placeholders_blocked", "All failing generated tests call explicit project placeholders; no safe test-only repair target remains.")
    if (has_generator_work
            and int(state.get("repair_attempt", 0)) < int(state.get("max_repair_attempts", 2))
            and int(state.get("llm_calls", 0)) < max_calls):
        return "repair"
    if state.get("critic_uncertain") and not has_generator_work:
        _record_stop_reason(state, "critic_uncertainty_without_repair_target",
                            "Critic evidence or score rationale is uncertain, and no grounded test, mutation, execution or coverage repair target remains. Preserve the candidate for explicit review instead of generating again.")
        return "finalize"
    if not has_generator_work:
        _record_stop_reason(state, "no_actionable_objective",
                            "No failing generated test, grounded Critic repair, uncovered measurable branch, or surviving mutant justifies another generation; preserve the current/best candidate and stop.")
        return "finalize"
    if int(state.get("llm_calls", 0)) >= max_calls:
        return "finalize"
    if int(state.get("iteration", 0)) + 1 < max(1, int(state.get("max_iterations", 2))):
        return "retry"
    if has_generator_work and int(state.get("repair_attempt", 0)) >= int(state.get("max_repair_attempts", 2)):
        _record_stop_reason(state, "repair_attempts_exhausted", f"Configured repair limit reached ({state.get('max_repair_attempts', 2)} attempts).")
        return "finalize"
    _record_stop_reason(state, "configured_iteration_limit", f"No actionable repair remains within {state.get('max_iterations', 2)} configured iteration(s).")
    return "finalize"


def _record_stop_reason(state, reason, detail):
    run_dir = state.get("run_dir")
    if not run_dir:
        return
    path = Path(run_dir) / "stop_reason.json"
    payload = {"reason": reason, "detail": detail, "timestamp": datetime.now(UTC).isoformat(), "iteration": int(state.get("iteration", 0)), "repair_attempt": int(state.get("repair_attempt", 0))}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _increment(state):
    iteration = int(state.get("iteration", 0))
    run_dir = state.get("run_dir")
    if run_dir:
        event = {
            "timestamp": datetime.now(UTC).isoformat(),
            "node": "retry",
            "status": "completed",
            "iteration": iteration,
        }
        with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    return {"iteration": iteration + 1, "current_iteration": iteration + 1, "repair_attempt": 0, "stage": "retrying"}


def _increment_repair(state):
    attempt = int(state.get("repair_attempt", 0)) + 1
    run_dir = state.get("run_dir")
    if run_dir:
        event = {
            "timestamp": datetime.now(UTC).isoformat(), "node": "repair",
            "status": "completed", "iteration": int(state.get("iteration", 0)),
            "repair_attempt": attempt, "targets": state.get("actionable_generator_targets", []),
        }
        with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
    return {"repair_attempt": attempt, "stage": "targeted_repair"}


def build_generic_workflow(checkpointer=None, *, interrupt_before=None):
    graph = StateGraph(TestingState)
    graph.add_node("analyze", _safe(analyze_node))
    graph.add_node("analyst", _safe(plan_node))
    graph.add_node("generator", _safe(generate_node))
    graph.add_node("validation", _safe(execute_node))
    graph.add_node("critic", _safe(critic_node))
    graph.add_node("retry", _increment)
    graph.add_node("repair", _increment_repair)
    graph.add_node("finalize", _safe(finalize_node))
    graph.add_edge(START, "analyze")
    graph.add_conditional_edges("analyze", _after, {"finalize": "finalize", "generator": "analyst"})
    graph.add_conditional_edges("analyst", _after_analyst, {"finalize": "finalize", "generator": "generator"})
    graph.add_conditional_edges("generator", _after_generation, {"finalize": "finalize", "critic": "critic", "validation": "validation"})
    graph.add_conditional_edges("validation", lambda s: "finalize" if s.get("run_error") else "critic", {"finalize": "finalize", "critic": "critic"})
    graph.add_conditional_edges("critic", _retry_or_finish, {"finalize": "finalize", "retry": "retry", "repair": "repair"})
    graph.add_edge("retry", "analyst")
    graph.add_edge("repair", "generator")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)
