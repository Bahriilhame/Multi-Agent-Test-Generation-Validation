"""Structured, persistent problem routing for generic workflow runs."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from tools.agent_contracts import ProblemTask


_CATEGORY_RULES = (
    ("CRITIC_SCHEMA_ERROR", re.compile(r"json|schema|critic response", re.I)),
    ("FIXTURE_CONFLICT", re.compile(r"fixture.*(shadow|conflict|already)|shadow.*fixture", re.I)),
    ("CONTEXT_ERROR", re.compile(r"undefined name|fixture.*not found|context", re.I)),
    ("IMPORT_ERROR", re.compile(r"importerror|no module named|cannot import", re.I)),
    ("SYNTAX_ERROR", re.compile(r"syntaxerror|invalid syntax", re.I)),
    ("DUPLICATE_TEST", re.compile(r"duplicate.*test|already exists|repeated existing test", re.I)),
    ("TEST_COLLECTION_ERROR", re.compile(r"collection|no tests collected|duplicate.*test", re.I)),
    ("DEPENDENCY_ERROR", re.compile(r"dependenc|no module named|package.*missing", re.I)),
    ("ENVIRONMENT_ERROR", re.compile(r"docker|timeout|runner|environment|permission denied", re.I)),
    ("WEAK_ASSERTION", re.compile(r"weak assertion|trivial assertion|assertion accepts incorrect|assert true", re.I)),
    ("COVERAGE_GAP", re.compile(r"coverage gap|uncovered branch|uncovered line|scenario missing", re.I)),
    ("ASSERTION_ERROR", re.compile(r"assertionerror|assert .*==|assert .* is", re.I)),
    ("GENERATION_ERROR", re.compile(r"generated output|generated module|invalid generated|response.*invalid", re.I)),
    ("WORKFLOW_ERROR", re.compile(r"workflow error|state transition|langgraph|node failed", re.I)),
)


def failure_signature(value: Any) -> str:
    """Return a stable exception signature, stripping volatile numeric values."""
    text = str(value or "")
    match = re.search(r"(?m)^([\w.]+(?:Error|Exception)):\s*(.+)$", text)
    if not match:
        return ""
    message = re.sub(r"\b\d+\b", "#", match.group(2).strip())
    return f"{match.group(1)}: {message}"[:400]


def classify_problem(text: str, *, source_defect: bool = False) -> str:
    if source_defect:
        return "SOURCE_DEFECT"
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(text or ""):
            return category
    return "TEST_EXECUTION_ERROR"


def build_problem_ledger(
    *,
    execution: dict[str, Any],
    baseline: dict[str, Any] | None = None,
    critic_issues: list[dict[str, Any]] | None = None,
    previous: list[dict[str, Any]] | None = None,
    iteration: int = 0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Create stable issue tasks and verify repairs only from current evidence."""
    baseline = baseline or {}
    previous = previous or []
    baseline_signatures = {
        signature for finding in baseline.get("test_failures", [])
        if (signature := failure_signature(finding.get("detail", "")))
    }
    generated_names = set(execution.get("generated_failed_tests", []))
    unrepairable_generated = set(execution.get("unrepairable_generated_tests", []))
    baseline_reproductions: set[str] = set()
    observed: list[dict[str, Any]] = []

    def add(category: str, owner: str, test_name: str, file_name: str, diagnosis: str,
            context: str, action: str, *, priority: str = "high", source: str = "execution") -> None:
        identity = "|".join((category, test_name, failure_signature(diagnosis) or diagnosis[:240]))
        task_id = hashlib.sha256(identity.encode("utf-8", errors="replace")).hexdigest()[:16]
        prior = next((item for item in previous if item.get("id") == task_id), {})
        previous_attempts = int(prior.get("attempts", 0))
        task = {
            "id": task_id, "category": category, "priority": priority, "owner": owner,
            "file": file_name, "test": test_name, "diagnosis": diagnosis[:1200],
            "context": context[:1600], "tools": ["pytest/JUnit evidence", "source and test inspection"],
            "expected_action": action, "action_result": prior.get("action_result", ""),
            "status": (
                "BLOCKED" if category == "SOURCE_DEFECT" else
                "IN_PROGRESS" if previous_attempts > 0 or source == "critic" else
                "ASSIGNED" if owner else "OPEN"
            ), "attempts": int(prior.get("attempts", 0)) + 1,
            "first_iteration": prior.get("first_iteration", iteration), "last_iteration": iteration,
            "verification": "not yet verified", "source": source if test_name else "workflow",
        }
        observed.append(task)

    for finding in execution.get("test_failures", []):
        test_name = str(finding.get("name", "unknown")).split("[", 1)[0]
        suite = str(finding.get("classname", ""))
        detail = str(finding.get("detail", ""))
        signature = failure_signature(detail)
        generated = (
            bool(finding.get("generated")) if "generated" in finding
            else test_name in generated_names or "smarttest_generated" in suite
        )
        source_placeholder = generated and test_name in unrepairable_generated
        repeats_baseline = generated and bool(signature) and signature in baseline_signatures
        if repeats_baseline:
            baseline_reproductions.add(test_name)
        category = (
            "SOURCE_DEFECT" if source_placeholder else
            "BASELINE_SIGNATURE_MATCH" if repeats_baseline else
            "GENERATED_IMPORT_ERROR" if generated and finding.get("phase") == "collection" and classify_problem(detail) == "IMPORT_ERROR" else
            classify_problem(detail)
        )
        owner = "critic" if source_placeholder or not generated else "generator"
        action = (
            "Record the explicit source placeholder; preserve the real failing test and do not rewrite its oracle or production code."
            if source_placeholder else
            "The exception signature also appears in the baseline; compare traceback source frames and the test oracle before deciding whether this is a test or project defect, then repair only when evidence supports it."
            if repeats_baseline else
            "Repair the generated module import from source-backed imports/manifests; do not add or install an undeclared dependency. Re-run collection before scoring."
            if generated and finding.get("phase") == "collection" and classify_problem(detail) == "IMPORT_ERROR" else
            "Repair only this generated test using the exact traceback and project test conventions, then rerun it."
            if generated else
            "Diagnose as a pre-existing suite/environment/source issue; never edit existing tests or project source."
        )
        add(category, owner, test_name, suite, signature or detail, detail, action,
            priority="critical" if category in {"SOURCE_DEFECT", "ENVIRONMENT_ERROR", "TEST_COLLECTION_ERROR", "GENERATED_IMPORT_ERROR"} else "high")

    for error in execution.get("generation_errors", []):
        category = classify_problem(str(error))
        add(category, "generator", "", "generated_tests/test_generated.py", str(error),
            str(error), "Repair the generated module, validate syntax/names/imports, and execute it before handoff.")

    for issue in critic_issues or []:
        test_name = str(issue.get("test_name", ""))
        category = str(issue.get("category", "test_defect")).upper()
        if category not in {"SOURCE_DEFECT", "ENVIRONMENT_DEFECT", "CONTRACT_UNCERTAINTY", "TEST_DEFECT"}:
            category = "TEST_DEFECT"
        severity = str(issue.get("severity", "major")).lower()
        owner = (
            "critic" if severity == "minor" else
            "generator" if category == "TEST_DEFECT" else
            "analyst" if category == "CONTRACT_UNCERTAINTY" else "critic"
        )
        diagnosis = f"{issue.get('reason', '')} Fix: {issue.get('suggestion', '')}"
        add(category, owner, test_name, "", diagnosis, str(issue.get("evidence", "")),
            str(issue.get("suggestion", "Review the evidence and propose a targeted correction.")) if severity != "minor" else "Optional improvement; no repair is required.",
            priority=severity.upper(), source="critic")

    passed = set(execution.get("generated_passed_tests", []))
    current_ids = {task["id"] for task in observed}
    for task in observed:
        # A semantic finding remains open until a later critic pass no longer
        # reports it. Pytest passing proves execution only, not correctness.
        if task["test"] and task["test"] in passed and task.get("source") != "critic":
            task.update(status="VERIFIED", verification="the generated test passed in this execution", action_result="repair verified by pytest")
    for old in previous:
        if old.get("id") in current_ids or old.get("status") == "VERIFIED":
            if old.get("status") == "VERIFIED" and old.get("id") not in current_ids:
                observed.append(old)
            continue
        retained = dict(old)
        verified_by_test = bool(retained.get("test") and retained.get("test") in passed)
        verified_by_suite = (
            not retained.get("test") and retained.get("owner") == "generator"
            and execution.get("exit_code") == 0
            and execution.get("execution_status") != "generation_error"
        )
        critic_cleared = retained.get("source") == "critic" and verified_by_test
        if (retained.get("owner") == "generator" and (verified_by_test or verified_by_suite)) or critic_cleared:
            retained["status"] = "VERIFIED"
            retained["verification"] = (
                "the test passed and the critic no longer reports this finding"
                if critic_cleared else "the previously failing generated test passed in the current execution"
                if verified_by_test else "the corrected suite passed validation and execution"
            )
            retained["action_result"] = "repair verified by pytest"
        else:
            retained["status"] = "UNRESOLVED"
            retained["verification"] = "not observed as fixed or rerun; retained for audit"
        retained["last_iteration"] = iteration
        observed.append(retained)
    # Avoid showing overlapping pytest and semantic findings as duplicate cards.
    unique: dict[str, dict[str, Any]] = {}
    for task in observed:
        key = task["id"]
        existing = unique.get(key)
        if existing is None or task.get("status") == "VERIFIED":
            unique[key] = task
    validated = []
    for task in unique.values():
        model = ProblemTask.model_validate(task) if hasattr(ProblemTask, "model_validate") else ProblemTask.parse_obj(task)
        validated.append(model.model_dump(mode="json") if hasattr(model, "model_dump") else model.dict())
    return validated, sorted(baseline_reproductions)


__all__ = ["build_problem_ledger", "classify_problem", "failure_signature"]
