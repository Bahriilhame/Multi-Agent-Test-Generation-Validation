"""Bounded LangGraph loop for arbitrary supported local projects."""

import json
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
                    elapsed = (datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds()
                    if elapsed >= float(budget):
                        raise TimeoutError(f"Global workflow timeout exceeded ({int(elapsed)}s / {int(budget)}s).")
            result = node(state)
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
            node_status = "failed" if result.get("run_error") else "partial" if trace and trace.get("status") == "partial" else "completed"
            event.update({"timestamp": datetime.now(UTC).isoformat(), "status": node_status})
            if run_dir:
                with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            return result
        except Exception as error:  # noqa: BLE001 - each node failure is recorded and routed to finalize.
            message = f"{type(error).__name__}: {error}"
            event.update({"timestamp": datetime.now(UTC).isoformat(), "status": "failed", "error": message})
            if run_dir:
                with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            return {"run_error": message, "errors": [*state.get("errors", []), message], "stage": "error"}
    return wrapped


def _after(state):
    # Full baseline coverage is not a reason to skip the generated-test
    # execution/critic/repair cycle. It only satisfies the coverage objective.
    return "finalize" if state.get("run_error") else "generator"


def _retry_or_finish(state):
    if state.get("run_error") or state.get("accepted") or state.get("stagnated") or state.get("critic_uncertain"):
        return "finalize"
    max_calls = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
    has_generator_work = bool(
        state.get("actionable_generator_targets")
        or state.get("critic_repair_targets")
        or (state.get("execution_result") or {}).get("generation_errors")
    )
    if (has_generator_work
            and int(state.get("repair_attempt", 0)) < int(state.get("max_repair_attempts", 2))
            and int(state.get("llm_calls", 0)) < max_calls):
        return "repair"
    if int(state.get("llm_calls", 0)) >= max_calls:
        return "finalize"
    if int(state.get("iteration", 0)) + 1 < max(1, int(state.get("max_iterations", 2))):
        return "retry"
    if has_generator_work and int(state.get("repair_attempt", 0)) >= int(state.get("max_repair_attempts", 2)):
        return "finalize"
    return "finalize"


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


def build_generic_workflow():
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
    graph.add_conditional_edges("analyst", lambda s: "finalize" if s.get("run_error") else "generator", {"finalize": "finalize", "generator": "generator"})
    graph.add_conditional_edges("generator", lambda s: "finalize" if s.get("run_error") else "critic" if s.get("generation_error") else "validation", {"finalize": "finalize", "critic": "critic", "validation": "validation"})
    graph.add_conditional_edges("validation", lambda s: "finalize" if s.get("run_error") else "critic", {"finalize": "finalize", "critic": "critic"})
    graph.add_conditional_edges("critic", _retry_or_finish, {"finalize": "finalize", "retry": "retry", "repair": "repair"})
    graph.add_edge("retry", "analyst")
    graph.add_edge("repair", "generator")
    graph.add_edge("finalize", END)
    return graph.compile()
