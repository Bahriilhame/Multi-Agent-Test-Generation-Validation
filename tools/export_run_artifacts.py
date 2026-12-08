"""Collect a SmartTest-AI run's evidence into a redacted ZIP archive.

The export intentionally excludes copied project source and Docker staging
trees. It includes agent prompts/responses, generated candidates, pytest/JUnit,
coverage reports, the final report, events and call telemetry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable


_SECRET_PATTERNS = (
    re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)([\"']?\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|secret|authorization)\b[\"']?\s*[:=]\s*[\"']?)([^\"'\s,;}\]]+)([\"']?)"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(://[^:/\s]+:)[^@/\s]+(@)"),
    re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----"),
)


def redact_text(text: str, *, run_dir: Path, project_root: str = "") -> str:
    """Mask common credential forms and machine-specific absolute paths."""
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 3:
            text = pattern.sub(lambda match: match.group(1) + "[REDACTED]" + match.group(3), text)
        elif pattern.groups == 2:
            text = pattern.sub(lambda match: match.group(1) + "[REDACTED]" + match.group(2), text)
        elif pattern.groups == 1:
            text = pattern.sub(lambda match: match.group(1) + "[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    replacements = [(str(run_dir), "<RUN_DIR>"), (str(run_dir).replace("\\", "/"), "<RUN_DIR>")]
    if project_root:
        replacements.extend(((project_root, "<PROJECT_PATH>"), (project_root.replace("\\", "/"), "<PROJECT_PATH>")))
    home = str(Path.home())
    replacements.extend(((home, "<HOME>"), (home.replace("\\", "/"), "<HOME>")))
    for source, replacement in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
        if source:
            text = text.replace(source, replacement)
    return text


def _is_evidence_file(path: Path, run_dir: Path) -> bool:
    relative = path.relative_to(run_dir)
    parts = relative.parts
    if len(parts) == 1:
        name = parts[0]
        return (
            name in {"report.json", "report.md", "events.jsonl", "llm_calls.json", "agent_traces.jsonl", "iteration_history.json", "problem_ledger.json"}
            or name.startswith(("analysis_plan_", "critic_response_"))
        )
    if parts[0] in {"prompts", "generated_tests"}:
        return True
    if parts[0] == "baseline":
        return (len(parts) >= 3 and parts[1] == "logs") or (len(parts) >= 4 and parts[1:3] == ("runtime", "results"))
    if parts[0].startswith(("iteration-", "repair-")):
        return (
            "logs" in parts[1:]
            or "generated_tests" in parts[1:]
            or len(parts) >= 3 and parts[1:3] == ("runtime", "results")
        ) and "app" not in parts
    return False


def _project_root_from_report(run_dir: Path) -> str:
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        return ""
    try:
        project = json.loads(report_path.read_text(encoding="utf-8")).get("project") or {}
        return str(project.get("root") or "")
    except (OSError, json.JSONDecodeError, AttributeError):
        return ""


def collect_artifacts(run_dir: str | Path, output: str | Path | None = None) -> Path:
    run_dir = Path(run_dir).expanduser().resolve()
    if not run_dir.is_dir():
        raise NotADirectoryError(run_dir)
    evidence = sorted(path for path in run_dir.rglob("*") if path.is_file() and _is_evidence_file(path, run_dir))
    if not evidence:
        raise FileNotFoundError(f"No SmartTest-AI evidence found in {run_dir}")
    output_path = Path(output).expanduser().resolve() if output else run_dir.parent / f"{run_dir.name}_artifacts.zip"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    project_root = _project_root_from_report(run_dir)
    manifest: dict[str, object] = {
        "run_id": run_dir.name,
        "project": run_dir.parent.name,
        "collected_at": datetime.now(UTC).isoformat(),
        "redaction": "Common credentials and local absolute paths are masked; inspect before sharing.",
        "files": [],
    }
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        file_rows = []
        for path in evidence:
            relative = path.relative_to(run_dir).as_posix()
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="replace")
            safe = redact_text(text, run_dir=run_dir, project_root=project_root).encode("utf-8")
            archive.writestr(relative, safe)
            file_rows.append({"path": relative, "size_bytes": len(safe), "sha256": hashlib.sha256(safe).hexdigest()})
        manifest["files"] = file_rows
        archive.writestr("COLLECTED_ARTIFACTS.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return output_path


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export redacted SmartTest-AI run evidence (without copied project source).")
    parser.add_argument("run_dir", type=Path, help="Run folder printed by platform_cli.py")
    parser.add_argument("--output", type=Path, help="ZIP destination (default: sibling <run_id>_artifacts.zip)")
    args = parser.parse_args(argv)
    try:
        output = collect_artifacts(args.run_dir, args.output)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
