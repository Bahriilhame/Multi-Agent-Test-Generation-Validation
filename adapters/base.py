"""Project discovery and adapter contracts for SmartTest-AI.

This module inventories project conventions independently from runnable adapter
support. The registry in ``adapters`` resolves the execution implementation.
"""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

IGNORED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "dist",
    "build", "__pycache__", ".pytest_cache", ".mypy_cache", ".tox",
    ".next", ".nuxt", ".turbo", ".cache", "coverage", "htmlcov",
    "target", "vendor", "bin", "obj", ".gradle", ".idea", ".vscode",
}


@dataclass
class ProjectInfo:
    root: str
    name: str
    languages: list[str] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    package_managers: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    config_files: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    supported: bool = False
    adapter: str | None = None
    unsupported_reason: str | None = None
    primary_language: str | None = None
    detected_test_tools: list[str] = field(default_factory=list)
    documentation_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProjectAdapter(ABC):
    """Common adapter API. Implementations own tool-specific behavior."""

    language: str
    adapter_id: str
    test_runner: str
    coverage_tool: str | None = None
    environment: str
    generic_workflow: bool = False

    @abstractmethod
    def supports(self, info: ProjectInfo) -> bool: ...

    @abstractmethod
    def detect_project(self, root: Path) -> ProjectInfo: ...

    @abstractmethod
    def analyze_coverage(self, root: Path, report_path: Path) -> dict[str, Any]: ...

    @abstractmethod
    def discover_tests(self, root: Path) -> list[Path]: ...

    @abstractmethod
    def generate_test_context(self, root: Path, info: ProjectInfo, limit: int = 16_000) -> str: ...

    @abstractmethod
    def execute_tests(self, root: Path, tests: Path, timeout: int = 120) -> dict[str, Any]: ...

    @abstractmethod
    def collect_results(self, report_path: Path) -> dict[str, Any]: ...


def _all_files(root: Path) -> list[Path]:
    # Prune generated/dependency trees before walking into them. Filtering after
    # rglob still traverses potentially millions of irrelevant files.
    files: list[Path] = []
    for current, directories, filenames in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in IGNORED_DIRS)
        base = Path(current)
        files.extend(base / name for name in filenames)
    return files


def inspect_project(root: str | Path) -> ProjectInfo:
    """Inventory languages, source/test files and ecosystem metadata."""
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Project directory does not exist: {root}")
    files = _all_files(root)
    rel = lambda paths: sorted(p.relative_to(root).as_posix() for p in paths)
    ext_language = {
        ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript",
        ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
        ".go": "Go", ".rs": "Rust", ".cs": "C#", ".rb": "Ruby", ".php": "PHP",
        ".swift": "Swift", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++",
    }
    counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    for p in files:
        if p.suffix in ext_language:
            lang = ext_language[p.suffix]
            counts[lang] = counts.get(lang, 0) + 1
            is_test = p.name.startswith("test_") or ".test." in p.name or ".spec." in p.name or "tests" in p.parts or "test" in p.parts
            if not is_test:
                source_counts[lang] = source_counts.get(lang, 0) + 1
    language_counts = source_counts or counts
    languages = sorted(language_counts, key=lambda x: (-language_counts[x], x))
    config_filenames = {"pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock", "pixi.lock", "environment.yml", "environment.yaml", "tox.ini", "Makefile", "pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml", "Gemfile", "composer.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", ".coveragerc", ".python-version", "runtime.txt", "Procfile"}
    configs = [p for p in files if p.name in config_filenames
               or p.name.startswith(("requirements", "Dockerfile", "docker-compose"))
               or p.name in {"compose.yml", "compose.yaml"}
               or (".github" in p.parts and "workflows" in p.parts and p.suffix.lower() in {".yml", ".yaml"})]
    documentation_names = {"README", "CONTRIBUTING", "ARCHITECTURE", "DESIGN", "DEVELOPMENT", "AGENTS"}
    documentation = [p for p in files if (p.stem.split(".")[0].upper() in documentation_names and p.suffix.lower() in {"", ".md", ".rst", ".txt"})
                     or ("docs" in p.parts and p.suffix.lower() in {".md", ".rst", ".txt"})]
    documentation.sort(key=lambda p: (0 if p.name.lower().startswith("readme") else 1, len(p.parts), p.as_posix().lower()))
    tests = [p for p in files if p.name.startswith(("test_",)) or ".test." in p.name or ".spec." in p.name or "tests" in p.parts or "test" in p.parts]
    sources = [p for p in files if p.suffix in ext_language and p not in tests]
    frameworks: set[str] = set()
    managers: set[str] = set()
    test_tools: set[str] = set()
    config_names = {p.name for p in configs}
    if "requirements.txt" in config_names or "setup.py" in config_names: managers.add("pip")
    if config_names.intersection({"Pipfile", "Pipfile.lock"}): managers.add("Pipenv")
    if "poetry.lock" in config_names: managers.add("Poetry")
    if "uv.lock" in config_names: managers.add("uv")
    if "pdm.lock" in config_names: managers.add("PDM")
    if config_names.intersection({"environment.yml", "environment.yaml"}): managers.add("Conda")
    if "pyproject.toml" in config_names:
        pyproject = next(p for p in configs if p.name == "pyproject.toml")
        pytext = pyproject.read_text(encoding="utf-8", errors="ignore").lower()
        if "[tool.poetry]" in pytext:
            managers.add("Poetry")
        elif "[tool.uv" in pytext:
            managers.add("uv")
        elif "[tool.pdm" in pytext:
            managers.add("PDM")
        else:
            managers.add("pip")
    if "package.json" in config_names: managers.add("npm")
    if "Dockerfile" in config_names or any(p.name.startswith("Dockerfile") for p in configs): managers.add("Docker")
    if "pnpm-lock.yaml" in config_names: managers.add("pnpm")
    if "yarn.lock" in config_names: managers.add("Yarn")
    if "pom.xml" in config_names: managers.add("Maven")
    if config_names.intersection({"build.gradle", "build.gradle.kts"}): managers.add("Gradle")
    if "go.mod" in config_names: managers.add("Go modules")
    if "Cargo.toml" in config_names: managers.add("Cargo")
    if "Gemfile" in config_names: managers.add("Bundler")
    if "composer.json" in config_names: managers.add("Composer")
    for p in files:
        if p.suffix == ".py" or p.name in {"requirements.txt", "pyproject.toml"}:
            try: txt = p.read_text(encoding="utf-8", errors="ignore").lower()
            except OSError: continue
            for marker, label in [("fastapi", "FastAPI"), ("flask", "Flask"), ("django", "Django"), ("pytest", "pytest"), ("unittest", "unittest"), ("coverage", "Coverage.py")]:
                if marker in txt: frameworks.add(label)
            if "pytest" in txt: test_tools.add("pytest")
            if "unittest" in txt: test_tools.add("unittest")
        if p.name == "package.json":
            try: data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError): data = {}
            deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
            for marker, label in [("react", "React"), ("jest", "Jest"), ("vitest", "Vitest"), ("express", "Express")]:
                if marker in deps: frameworks.add(label)
            for marker in ("jest", "vitest", "mocha", "jasmine"):
                if marker in deps: test_tools.add(marker)
        if p.name in {"pom.xml", "build.gradle", "build.gradle.kts"}:
            try: txt = p.read_text(encoding="utf-8", errors="ignore").lower()
            except OSError: continue
            if "spring-boot" in txt or "org.springframework.boot" in txt: frameworks.add("Spring Boot")
            if "junit" in txt or "org.junit" in txt: frameworks.add("JUnit")
            if "junit" in txt or "org.junit" in txt: test_tools.add("JUnit")
    if "go.mod" in config_names: test_tools.add("go test")
    if "Cargo.toml" in config_names: test_tools.add("cargo test")
    if "Gemfile" in config_names:
        gemfile = next((p for p in configs if p.name == "Gemfile"), None)
        if gemfile and "rspec" in gemfile.read_text(encoding="utf-8", errors="ignore").lower(): test_tools.add("RSpec")
    if "composer.json" in config_names:
        try:
            composer = json.loads(next(p for p in configs if p.name == "composer.json").read_text(encoding="utf-8"))
            if "phpunit/phpunit" in {**composer.get("require", {}), **composer.get("require-dev", {})}: test_tools.add("PHPUnit")
        except (OSError, json.JSONDecodeError):
            pass
    return ProjectInfo(
        root=str(root), name=root.name, languages=languages,
        frameworks=sorted(frameworks), package_managers=sorted(managers),
        source_files=rel(sources), test_files=rel(tests), config_files=rel(configs),
        entry_points=rel([p for p in sources if p.name in {"main.py", "app.py", "__main__.py", "index.js", "index.ts", "main.go", "Main.java", "Application.java"}]),
        supported=False, adapter=None,
        unsupported_reason="No executable adapter is registered for the detected primary language.",
        primary_language=languages[0] if languages else None,
        detected_test_tools=sorted(test_tools),
        documentation_files=rel(documentation[:80]),
    )
