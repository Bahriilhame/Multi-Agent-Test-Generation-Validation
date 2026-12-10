"""Select benchmark instances with measurable baseline line/branch gaps."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from experiments import benchmark_pipeline as protocol
from sandbox.generic_runner import run_in_docker


def _rank_screened(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    eligible = [row for row in rows if row.get("status") == "passed" and
                ((row.get("line_coverage") is not None and row["line_coverage"] < 99.99) or
                 (row.get("branch_coverage") is not None and row["branch_coverage"] < 99.99))]
    return sorted(eligible, key=lambda row: (
        min(row.get("line_coverage", 100), row.get("branch_coverage", 100)),
        row.get("line_coverage", 100), row.get("branch_coverage", 100), row["task_id"],
    ))[:limit]


def screen(benchmark: str, *, scan_limit: int, select_limit: int, seed: int, output: Path,
           image: str, timeout: int) -> dict[str, Any]:
    tasks, fingerprint = protocol._load(benchmark)
    candidates = protocol._select(benchmark, tasks, [], scan_limit, seed)
    rows = []
    for task in candidates:
        task_id = protocol._task_id(benchmark, task)
        visible, holdout, split = protocol._partial_reference_split(benchmark, task, seed)
        folder = output / benchmark / protocol._safe_id(task_id)
        project = folder / "project"
        protocol._write_case(project, protocol._solution(benchmark, task), visible)
        result = run_in_docker(project, folder / "execution", "", image=image, timeout_seconds=timeout)
        line, branch = protocol._coverage(result)
        rows.append({"task_id": task_id, "status": "passed" if result.get("exit_code") == 0 else "failed",
                     "line_coverage": line, "branch_coverage": branch,
                     "visible_reference_checks": split.get("initial_checks"),
                     "holdout_checks": split.get("holdout_checks"),
                     "holdout_sha256": __import__("hashlib").sha256(holdout.encode()).hexdigest() if holdout else None,
                     "execution_status": result.get("execution_status"), "duration_seconds": result.get("duration_seconds")})
    selected = _rank_screened(rows, select_limit)
    return {"benchmark": benchmark, "dataset_fingerprint": fingerprint, "seed": seed,
            "suite_profile": "partial", "agent_visible_suite": "partial reference only",
            "scan_count": len(rows), "selected_undercovered": selected, "scanned": rows,
            "status": "selected" if selected else "no_undercovered_passed_instance"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", choices=("humaneval", "mbpp"), required=True)
    parser.add_argument("--scan-limit", type=int, default=16)
    parser.add_argument("--select-limit", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--image", default=protocol.DEFAULT_IMAGE)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--output", type=Path, default=Path("experiments/coverage-screen"))
    args = parser.parse_args()
    if min(args.scan_limit, args.select_limit, args.timeout) < 1:
        parser.error("scan-limit, select-limit and timeout must be positive")
    report = screen(args.benchmark, scan_limit=args.scan_limit, select_limit=args.select_limit,
                    seed=args.seed, output=args.output.resolve(), image=args.image, timeout=args.timeout)
    report_path = args.output.resolve() / f"{args.benchmark}-coverage-screen.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "selected": report["selected_undercovered"],
                      "report": str(report_path)}, ensure_ascii=False, indent=2))
    return 0 if report["selected_undercovered"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
