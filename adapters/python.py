"""Python/pytest adapter used by generic project workflows."""

from __future__ import annotations

import json
import configparser
import fnmatch
import os
import tomllib
from pathlib import Path
from typing import Any

from adapters.base import IGNORED_DIRS, ProjectAdapter, ProjectInfo, inspect_project


class PythonAdapter(ProjectAdapter):
    language = "Python"
    adapter_id = "python"
    test_runner = "pytest"
    coverage_tool = "coverage.py"
    environment = "docker"
    generic_workflow = True

    def supports(self, info: ProjectInfo) -> bool:
        return info.primary_language == self.language and any(path.endswith(".py") for path in info.source_files)

    def detect_project(self, root: Path) -> ProjectInfo:
        info = inspect_project(root)
        if not self.supports(info):
            raise ValueError(info.unsupported_reason or f"No supported Python application source found under {root}")
        info.supported = True
        info.adapter = self.adapter_id
        info.unsupported_reason = None
        return info

    def discover_tests(self, root: Path) -> list[Path]:
        # Include every conftest.py, including the repository root and nested
        # test packages. Root conftest fixtures are visible to the generated
        # suite even though older discovery omitted them from the agent context.
        patterns = ["test_*.py", "*_test.py"]
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            try:
                options = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace")).get("tool", {}).get("pytest", {}).get("ini_options", {})
                configured = options.get("python_files")
                if isinstance(configured, str):
                    patterns = configured.split()
                elif isinstance(configured, list) and configured:
                    patterns = [str(item) for item in configured]
            except (OSError, tomllib.TOMLDecodeError):
                pass
        for config_name in ("pytest.ini", "tox.ini", "setup.cfg"):
            config_path = root / config_name
            if not config_path.is_file():
                continue
            parser = configparser.ConfigParser()
            try:
                parser.read_string(config_path.read_text(encoding="utf-8", errors="replace"))
                for section in ("pytest", "tool:pytest"):
                    configured = parser.get(section, "python_files", fallback="")
                    if configured.strip():
                        patterns = configured.split()
                        break
            except (OSError, configparser.Error):
                pass
        found = []
        for current, directories, filenames in os.walk(root):
            directories[:] = sorted(name for name in directories if name not in IGNORED_DIRS)
            base = Path(current)
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = base / filename
                relative_parts = path.relative_to(root).parts
                if filename == "conftest.py" or any(fnmatch.fnmatch(filename, pattern) for pattern in patterns):
                    found.append(path)
        return sorted(found)

    def generate_test_context(self, root: Path, info: ProjectInfo, limit: int = 16_000) -> str:
        chunks, used = [], 0
        for rel in info.source_files:
            p = root / rel
            try: content = p.read_text(encoding="utf-8")
            except (OSError, UnicodeError): continue
            chunk = f"\n# Source: {rel}\n```python\n{content}\n```\n"
            if used + len(chunk) > limit: break
            chunks.append(chunk); used += len(chunk)
        return "".join(chunks)

    def analyze_coverage(self, root: Path, report_path: Path) -> dict[str, Any]:
        from sandbox.generic_runner import run_in_docker
        result = run_in_docker(root, report_path.parent, "")
        if result.get("coverage"):
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(result["coverage"], indent=2), encoding="utf-8")
        return {"available": result.get("coverage") is not None, "totals": (result.get("coverage") or {}).get("totals", {}), "files": (result.get("coverage") or {}).get("files", {}), "exit_code": result["exit_code"], "output": result["output"]}

    def execute_tests(self, root: Path, tests: Path, timeout: int = 120) -> dict[str, Any]:
        from sandbox.generic_runner import run_in_docker
        generated = tests.read_text(encoding="utf-8")
        return run_in_docker(root, tests.parent, generated, timeout_seconds=timeout)

    def collect_results(self, report_path: Path) -> dict[str, Any]:
        if not report_path.is_file():
            return {"available": False, "files": {}, "totals": {}}
        data = json.loads(report_path.read_text(encoding="utf-8"))
        return {"available": True, "files": data.get("files", {}), "totals": data.get("totals", {})}
