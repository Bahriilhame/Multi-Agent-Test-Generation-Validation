"""Generic, isolated Python mutation checks for generated pytest suites."""
from __future__ import annotations

import ast
import copy
import json
import hashlib
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from sandbox.generic_runner import run_in_docker

EXCLUDED_PARTS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".tox", "tests", "test", "site-packages"}
COPY_IGNORES = {".git", ".venv", "venv", "__pycache__", "node_modules", ".tox", "site-packages"}


class _Mutator(ast.NodeTransformer):
    def __init__(self, target: tuple[str, int, str]):
        self.target = target
        self.changed = False

    def visit_BinOp(self, node):
        self.generic_visit(node)
        if not self.changed and (type(node.op).__name__, node.lineno, "operator") == self.target:
            replacements = {"Add": ast.Sub, "Sub": ast.Add, "Mult": ast.FloorDiv, "FloorDiv": ast.Mult, "Div": ast.Mult, "Mod": ast.Add}
            if type(node.op).__name__ in replacements:
                node.op = replacements[type(node.op).__name__]()
                self.changed = True
        return node

    def visit_Compare(self, node):
        self.generic_visit(node)
        for index, operator in enumerate(node.ops):
            key = (type(operator).__name__, node.lineno, f"compare:{index}")
            if not self.changed and key == self.target:
                replacements = {"Eq": ast.NotEq, "NotEq": ast.Eq, "Lt": ast.GtE, "LtE": ast.Gt, "Gt": ast.LtE, "GtE": ast.Lt}
                if type(operator).__name__ in replacements:
                    node.ops[index] = replacements[type(operator).__name__]()
                    self.changed = True
        return node

    def visit_Constant(self, node):
        if ("Constant", getattr(node, "lineno", 0), "literal") == self.target:
            if isinstance(node.value, bool):
                self.changed = True
                return ast.copy_location(ast.Constant(value=not node.value), node)
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                self.changed = True
                return ast.copy_location(ast.Constant(value=node.value + 1), node)
        return node


def _targets(tree: ast.Module) -> list[tuple[str, int, str]]:
    found: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and type(node.op).__name__ in {"Add", "Sub", "Mult", "FloorDiv", "Div", "Mod"}:
            found.append((type(node.op).__name__, node.lineno, "operator"))
        elif isinstance(node, ast.Compare):
            found.extend((type(op).__name__, node.lineno, f"compare:{i}") for i, op in enumerate(node.ops) if type(op).__name__ in {"Eq", "NotEq", "Lt", "LtE", "Gt", "GtE"})
        elif isinstance(node, ast.Constant) and isinstance(node.value, (bool, int, float)):
            found.append(("Constant", getattr(node, "lineno", 0), "literal"))
    # ast.walk can expose equivalent operator locations through enclosing
    # nodes; one source location is one mutant, otherwise the score is
    # inflated by running the same mutation more than once.
    return list(dict.fromkeys(found))


def _source_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if not (set(path.relative_to(root).parts) & EXCLUDED_PARTS) and not path.is_symlink())


def _diverse_mutant_sample(candidates: list[dict[str, Any]], limit: int, seed: int = 0) -> list[dict[str, Any]]:
    """Round-robin mutation classes so a small budget does not sample only one operator family."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in candidates:
        category = str(item["target"][2]).split(":", 1)[0]
        groups.setdefault(category, []).append(item)
    for category, rows in groups.items():
        rows.sort(key=lambda row: hashlib.sha256(f"{seed}:{row['file']}:{row['target']}".encode()).hexdigest())
    ordered: list[dict[str, Any]] = []
    categories = sorted(groups)
    while len(ordered) < min(limit, len(candidates)):
        advanced = False
        for category in categories:
            if groups[category]:
                ordered.append(groups[category].pop(0))
                advanced = True
                if len(ordered) >= limit:
                    break
        if not advanced:
            break
    return ordered


def run_mutation_testing(
    project_root: str | Path,
    tests_source: str,
    run_dir: str | Path,
    *,
    image: str,
    timeout_seconds: int = 120,
    max_mutants: int = 20,
    baseline_clean: bool = True,
    compare_baseline: bool = False,
    seed: int = 0,
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Mutate source copies and execute the same suite in the constrained Docker runner."""
    started = time.perf_counter()
    root = Path(project_root).resolve()
    output = Path(run_dir).resolve()
    if environment is None:
        # Resolve once for the entire mutation batch. The per-mutant Docker
        # executions reuse this ephemeral mapping without checkpointing values.
        from tools.project_intelligence import resolve_runner_environment

        environment = resolve_runner_environment(root, output).get("values", {})
    if max_mutants < 1 or max_mutants > 100:
        raise ValueError("max_mutants must be between 1 and 100")
    if not baseline_clean:
        result = {"status": "skipped", "reason": "baseline suite has failures; mutation score would be misleading", "mutants": [], "duration_seconds": round(time.perf_counter() - started, 3)}
        _save_report(output, result)
        return result
    candidates = []
    for path in _source_files(root):
        try:
            original = path.read_text(encoding="utf-8")
            tree = ast.parse(original)
        except (OSError, SyntaxError, UnicodeError):
            continue
        for target in _targets(tree):
            mutant_tree = copy.deepcopy(tree)
            mutator = _Mutator(target)
            mutant_tree = mutator.visit(mutant_tree)
            if not mutator.changed:
                continue
            ast.fix_missing_locations(mutant_tree)
            candidates.append({"file": str(path.relative_to(root)), "target": target, "source": ast.unparse(mutant_tree) + "\n"})
    candidates = _diverse_mutant_sample(candidates, max_mutants, seed)
    if not candidates:
        result = {"status": "no_mutants", "reason": "no supported source operators or literals found", "mutants": [], "mutation_score": None, "duration_seconds": round(time.perf_counter() - started, 3)}
        _save_report(output, result)
        return result

    results = []
    # Keep disposable copies beside the report rather than under it: the Docker
    # runner detects platform experiment folders and intentionally omits them
    # when staging the project, so placing copies there would hide source tests.
    work_root = Path(tempfile.mkdtemp(prefix=f"smarttest_{root.name}_{output.name}_mutation_", dir=root.parent))
    work_root.mkdir(parents=True, exist_ok=True)
    try:
        for index, candidate in enumerate(candidates, start=1):
            project_copy = work_root / f"mutant-{index:03d}"
            # Keep project tests and conftest.py: the runner stages and executes
            # them alongside generated tests, and their fixtures are required.
            shutil.copytree(
                root, project_copy, symlinks=True,
                ignore=lambda _folder, names: [name for name in names if name in COPY_IGNORES or name.startswith(".env") or Path(name).suffix.lower() in {".pem", ".key", ".p12", ".pfx"}],
            )
            target_path = project_copy / candidate["file"]
            target_path.write_text(candidate["source"], encoding="utf-8")
            baseline_execution = None
            if compare_baseline:
                baseline_execution = run_in_docker(
                    project_copy, output / "mutants" / f"mutant-{index:03d}" / "baseline", "",
                    timeout_seconds=timeout_seconds, image=image,
                    environment=environment,
                )
                baseline_invalid = (
                    baseline_execution.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected", "generation_error"}
                    or baseline_execution.get("collected", 0) <= 0
                    or baseline_execution.get("errors", 0) > 0
                    or baseline_execution.get("collection_errors", 0) > 0
                )
                if baseline_invalid:
                    results.append({
                        "id": f"M{index:03d}", "file": candidate["file"], "mutation": candidate["target"],
                        "status": "invalid", "failed_tests": [], "baseline_status": "invalid",
                        "incremental_status": "invalid", "failure_details": (baseline_execution.get("runner_diagnostic") or baseline_execution.get("failure_details") or "")[:1200],
                        "execution_status": baseline_execution.get("execution_status"),
                        "collected": baseline_execution.get("collected", 0),
                    })
                    break
            execution = run_in_docker(
                project_copy, output / "mutants" / f"mutant-{index:03d}" / "candidate", tests_source,
                timeout_seconds=timeout_seconds, image=image,
                environment=environment,
            )
            infra_error = (
                execution.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected", "generation_error"}
                or execution.get("collected", 0) <= 0
                or execution.get("errors", 0) > 0
                or execution.get("collection_errors", 0) > 0
            )
            status = "timeout" if execution.get("timed_out") else "invalid" if infra_error else "killed" if execution.get("exit_code") != 0 else "survived"
            baseline_status = None
            incremental_status = None
            if baseline_execution is not None:
                baseline_invalid = (
                    baseline_execution.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected", "generation_error"}
                    or baseline_execution.get("collected", 0) <= 0
                    or baseline_execution.get("errors", 0) > 0
                    or baseline_execution.get("collection_errors", 0) > 0
                )
                baseline_status = (
                    "invalid" if baseline_invalid else
                    "killed" if baseline_execution.get("exit_code") != 0 else "survived"
                )
                incremental_status = (
                    "invalid" if baseline_invalid or infra_error else
                    "baseline_already_killed" if baseline_status == "killed" else
                    "killed" if status == "killed" else "survived"
                )
            results.append({
                "id": f"M{index:03d}", "file": candidate["file"], "mutation": candidate["target"],
                "status": status, "failed_tests": execution.get("generated_failed_tests", []),
                "baseline_status": baseline_status, "incremental_status": incremental_status,
                "failure_details": execution.get("failure_details", "")[:1200],
                "execution_status": execution.get("execution_status"),
                "collected": execution.get("collected", 0),
            })
            # A runner/collection outage invalidates this and later mutation
            # evidence. Stop instead of repeating identical Docker failures.
            if infra_error or execution.get("timed_out"):
                break
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    executed = [item for item in results if item["status"] in {"killed", "survived"}]
    killed = sum(item["status"] == "killed" for item in executed)
    unavailable = not executed and bool(results) and any(item["status"] in {"invalid", "timeout"} for item in results)
    result = {
        "status": "unavailable" if unavailable else "completed" if len(results) == len(candidates) and not any(item["status"] == "invalid" for item in results) else "partial",
        "mutants_generated": len(candidates), "mutants_executed": len(executed),
        "killed": killed, "survived": sum(item["status"] == "survived" for item in executed),
        "timeouts": sum(item["status"] == "timeout" for item in results),
        "mutation_score": round(100 * killed / len(executed), 2) if executed else None,
        "mutants": results,
    }
    if unavailable:
        result["reason"] = str(results[0].get("failure_details") or results[0].get("execution_status") or "No mutant produced valid pytest evidence.")[:1200]
    if compare_baseline:
        incremental = [item for item in results if item.get("incremental_status") in {"killed", "survived"}]
        incremental_killed = sum(item["incremental_status"] == "killed" for item in incremental)
        result.update({
            "baseline_comparison": "same mutated source, reference suite alone vs reference plus generated suite",
            "incremental_mutants_executed": len(incremental),
            "incremental_killed": incremental_killed,
            "incremental_survived": sum(item["incremental_status"] == "survived" for item in incremental),
            "baseline_already_killed": sum(item.get("incremental_status") == "baseline_already_killed" for item in results),
            "incremental_mutation_score": round(100 * incremental_killed / len(incremental), 2) if incremental else None,
        })
    result["duration_seconds"] = round(time.perf_counter() - started, 3)
    _save_report(output, result)
    return result


def _save_report(folder: Path, result: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mutation_results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Generic mutation testing", "", f"- Status: `{result.get('status')}`", f"- Generated/executed: {result.get('mutants_generated', 0)}/{result.get('mutants_executed', 0)}", f"- Killed: {result.get('killed', 0)}", f"- Survived: {result.get('survived', 0)}", f"- Timeouts: {result.get('timeouts', 0)}", f"- Mutation score: {result.get('mutation_score')}%", "", "| ID | File | Mutation | Status | Failing generated tests |", "|---|---|---|---|---|"]
    for mutant in result.get("mutants", []):
        lines.append(f"| {mutant['id']} | `{mutant['file']}` | `{mutant['mutation']}` | {mutant['status']} | {', '.join(mutant['failed_tests'])} |")
    if result.get("reason"):
        lines.extend(["", f"Reason: {result['reason']}"])
    (folder / "mutation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
