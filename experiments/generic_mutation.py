"""Generic, isolated Python mutation checks for generated pytest suites."""
from __future__ import annotations

import ast
import copy
import json
import shutil
import tempfile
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
    return found


def _source_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if not (set(path.relative_to(root).parts) & EXCLUDED_PARTS) and not path.is_symlink())


def run_mutation_testing(
    project_root: str | Path,
    tests_source: str,
    run_dir: str | Path,
    *,
    image: str,
    timeout_seconds: int = 120,
    max_mutants: int = 20,
    baseline_clean: bool = True,
) -> dict[str, Any]:
    """Mutate source copies and execute the same suite in the constrained Docker runner."""
    root = Path(project_root).resolve()
    output = Path(run_dir).resolve()
    if max_mutants < 1 or max_mutants > 100:
        raise ValueError("max_mutants must be between 1 and 100")
    if not baseline_clean:
        result = {"status": "skipped", "reason": "baseline suite has failures; mutation score would be misleading", "mutants": []}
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
    candidates = candidates[:max_mutants]
    if not candidates:
        result = {"status": "no_mutants", "reason": "no supported source operators or literals found", "mutants": [], "mutation_score": None}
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
            execution = run_in_docker(
                project_copy, output / "mutants" / f"mutant-{index:03d}", tests_source,
                timeout_seconds=timeout_seconds, image=image,
            )
            infra_error = (
                execution.get("execution_status") in {"environment_error", "collection_error", "generation_error"}
                or execution.get("collected", 0) <= 0
                or execution.get("errors", 0) > 0
                or execution.get("collection_errors", 0) > 0
            )
            status = "timeout" if execution.get("timed_out") else "invalid" if infra_error else "killed" if execution.get("exit_code") != 0 else "survived"
            results.append({
                "id": f"M{index:03d}", "file": candidate["file"], "mutation": candidate["target"],
                "status": status, "failed_tests": execution.get("generated_failed_tests", []),
                "failure_details": execution.get("failure_details", "")[:1200],
                "execution_status": execution.get("execution_status"),
                "collected": execution.get("collected", 0),
            })
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    executed = [item for item in results if item["status"] in {"killed", "survived"}]
    killed = sum(item["status"] == "killed" for item in executed)
    result = {
        "status": "completed" if len(results) == len(candidates) and not any(item["status"] == "invalid" for item in results) else "partial",
        "mutants_generated": len(candidates), "mutants_executed": len(executed),
        "killed": killed, "survived": sum(item["status"] == "survived" for item in executed),
        "timeouts": sum(item["status"] == "timeout" for item in results),
        "mutation_score": round(100 * killed / len(executed), 2) if executed else None,
        "mutants": results,
    }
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
