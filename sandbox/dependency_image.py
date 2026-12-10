"""Build a cached, project-specific Python test image from detected dependencies."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from pathlib import Path

BASE_IMAGE = "smarttest-runner:latest"
IMAGE_BUILDER_VERSION = "project-deps-v2-uid-independent"
SYSTEM_BUILD_DEPENDENCIES = {
    "mysqlclient": {"pkg-config", "default-libmysqlclient-dev", "build-essential"},
    "psycopg2": {"libpq-dev", "build-essential"},
    "psycopg2-binary": set(),
    "lxml": {"libxml2-dev", "libxslt1-dev", "zlib1g-dev", "build-essential"},
    "pillow": {"libjpeg-dev", "zlib1g-dev", "libfreetype6-dev"},
    "cryptography": {"libssl-dev", "libffi-dev", "build-essential"},
    "cffi": {"libffi-dev", "build-essential"},
    "python-ldap": {"libldap2-dev", "libsasl2-dev", "libssl-dev", "build-essential"},
    "pycairo": {"libcairo2-dev", "pkg-config", "build-essential"},
    "opencv-python": {"libgl1", "libglib2.0-0"},
    "opencv-python-headless": {"libglib2.0-0"},
}
IMPORT_TO_DISTRIBUTION = {
    "PIL": "Pillow",
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python-headless",
    "Crypto": "pycryptodome",
    "dateutil": "python-dateutil",
    "flask_sqlalchemy": "Flask-SQLAlchemy",
    "jwt": "PyJWT",
    "MySQLdb": "mysqlclient",
    "OpenSSL": "pyOpenSSL",
    "psycopg2": "psycopg2-binary",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
}
BASE_MODULES = set(sys.stdlib_module_names) | {
    "pytest", "coverage", "pluggy", "packaging", "langsmith", "pydantic",
    "typing_extensions", "iniconfig", "pygments", "exceptiongroup",
}


class DependencyImageBuildError(RuntimeError):
    """Classified infrastructure/build blocker retained in run events and reports."""

    def __init__(self, message: str, *, category: str, phase: str, retryable: bool = False):
        super().__init__(message)
        self.category = category
        self.phase = phase
        self.retryable = retryable


def _classify_build_failure(detail: str) -> tuple[str, bool]:
    text = detail.lower()
    if any(marker in text for marker in ("tls handshake timeout", "i/o timeout", "context deadline exceeded", "connection reset", "temporary failure in name resolution", "no such host", "failed to resolve source metadata", "error getting credentials")):
        return "network", True
    if any(marker in text for marker in ("no space left on device", "failed to register layer", "overlay2", "snapshotter", "disk quota exceeded", "input/output error")):
        return "storage", False
    if any(marker in text for marker in ("requires a different python", "requires-python", "unsupported python", "python version is not supported", "no matching distribution found")):
        return "python_or_dependency_compatibility", False
    if any(marker in text for marker in ("pip install", "could not build wheels", "subprocess-exited-with-error", "apt-get", "pkg-config", "dependency")):
        return "dependency", False
    return "docker_build", False


def _docker_build(command: list[str], *, timeout: int, label: str,
                  progress: Callable[[str, str, str | None], None] | None = None,
                  retries: int = 2) -> subprocess.CompletedProcess:
    """Retry only classified transient network failures; never retry storage/dependency faults."""
    attempts = max(0, min(3, retries)) + 1
    for attempt in range(1, attempts + 1):
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            out = error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
            err = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
            detail = (out + "\n" + err)[-6000:]
            category, retryable = _classify_build_failure(detail)
            if category == "docker_build":
                category, retryable = "build_timeout", False
            if retryable and attempt < attempts:
                delay = min(4.0, float(attempt))
                if progress:
                    progress("retry", f"Délai réseau Docker dépassé · nouvelle tentative {attempt}/{attempts - 1} dans {delay:.0f} s", detail[-1200:])
                time.sleep(delay)
                continue
            raise DependencyImageBuildError(
                f"Docker {label} exceeded {timeout}s ({category}):\n{detail}",
                category=category, phase=label, retryable=retryable,
            ) from error
        if result.returncode == 0:
            return result
        detail = (result.stdout or "") + "\n" + (result.stderr or "")
        category, retryable = _classify_build_failure(detail)
        if not retryable or attempt == attempts:
            raise DependencyImageBuildError(
                f"Docker {label} failed ({category}) after {attempt} attempt(s):\n{detail[-6000:]}",
                category=category, phase=label, retryable=retryable,
            )
        delay = min(4.0, float(attempt))
        if progress:
            progress("retry", f"Incident réseau Docker · nouvelle tentative {attempt}/{attempts - 1} dans {delay:.0f} s", detail[-1200:])
        time.sleep(delay)
    raise AssertionError("unreachable")


def _image_python_minor(image: str) -> str | None:
    """Read Python-version metadata from a local image without starting a container."""
    try:
        result = subprocess.run(["docker", "image", "inspect", "--format", "{{json .Config}}", image],
                                capture_output=True, text=True, check=False, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode:
        return None
    try:
        config = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    env = config.get("Env") or []
    labels = config.get("Labels") or {}
    candidates = [labels.get("org.smarttest.python-version")]
    candidates.extend(value.split("=", 1)[1] for value in env if value.startswith("PYTHON_VERSION="))
    for value in candidates:
        match = re.match(r"(3\.\d+)", str(value or ""))
        if match:
            return match.group(1)
    return None


def _uses_compatible_local_runner(root: Path) -> bool:
    version = _python_version(root)
    return version is None or _image_python_minor(BASE_IMAGE) == version


def _python_version(root: Path) -> str | None:
    """Choose a supported Python minor version from common project metadata."""
    candidates: list[str] = []
    for name in (".python-version", "runtime.txt"):
        path = root / name
        if path.is_file():
            match = re.search(r"(?:python[-= ]*)?(3\.\d+)", path.read_text(encoding="utf-8", errors="replace"), re.IGNORECASE)
            if match:
                candidates.append(match.group(1))
                break
    requirements: list[str] = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
            project = data.get("project", {})
            if project.get("requires-python"):
                requirements.append(str(project["requires-python"]))
            poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
            if poetry:
                requirements.append(str(poetry.get("version", "")) if isinstance(poetry, dict) else str(poetry))
        except (tomllib.TOMLDecodeError, OSError):
            pass
    for name in ("setup.cfg", "tox.ini"):
        path = root / name
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"(?im)^\s*python_requires\s*=\s*([^\n]+)", content)
            if match:
                requirements.append(match.group(1).strip())
            envs = re.search(r"(?im)^\s*envlist\s*=\s*([^\n]+)", content)
            if envs:
                versions = re.findall(r"py(3\d{1,2})", envs.group(1))
                if versions:
                    parsed = [f"3.{int(value[1:])}" for value in versions]
                    candidates.append(max(parsed))
    if candidates:
        pin = candidates[0]
        if not requirements:
            return pin
        try:
            from packaging.specifiers import SpecifierSet
            if all(pin in SpecifierSet(value.replace("^", ">=")) for value in requirements if value):
                return pin
        except (ImportError, ValueError):
            pass
    if requirements:
        try:
            from packaging.specifiers import SpecifierSet
            specs = [SpecifierSet(value.replace("^", ">=")) for value in requirements if value]
            allowed = [version for version in ("3.12", "3.13", "3.11", "3.10", "3.9", "3.8")
                       if all(version in spec for spec in specs)]
            if allowed:
                return allowed[0]
            raise DependencyImageBuildError(
                "Project Python constraints are incompatible with the supported runner versions (3.8–3.13): "
                + ", ".join(requirements), category="python_incompatibility", phase="python_version",
            )
        except (ImportError, ValueError):
            pass
    return None


def _system_dependencies(dependencies: list[str]) -> list[str]:
    selected = set()
    for requirement in dependencies:
        name = re.split(r"[<=>!~;\[]", requirement.strip(), maxsplit=1)[0].strip().lower().replace("_", "-")
        selected.update(SYSTEM_BUILD_DEPENDENCIES.get(name, set()))
    return sorted(selected)


def _project_dependencies(root: Path, extra_modules: list[str] | None = None) -> tuple[list[str], list[str]]:
    requirements: list[Path] = sorted(root.glob("requirements*.txt"))
    deps: list[str] = []
    for path in requirements:
        deps.append(path.read_text(encoding="utf-8", errors="replace"))

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
        project = data.get("project", {})
        deps.extend(project.get("dependencies", []))
        for group in project.get("optional-dependencies", {}).values():
            deps.extend(group)
        poetry = data.get("tool", {}).get("poetry", {})
        for name, value in poetry.get("dependencies", {}).items():
            if name.lower() == "python":
                continue
            deps.append(_poetry_requirement(name, value))
        for group in poetry.get("group", {}).values():
            for name, value in group.get("dependencies", {}).items():
                deps.append(_poetry_requirement(name, value))

    project_modules: set[str] = set()
    imported: set[str] = set()
    for path in root.rglob("*.py"):
        relative = path.relative_to(root)
        if any(part in {".git", ".venv", "venv", "tests", "test", "__pycache__", "node_modules", ".tox", ".mypy_cache"} for part in relative.parts):
            continue
        project_modules.add(path.stem)
        project_modules.update(part for part in relative.parent.parts if part.isidentifier())
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
    inferred = sorted((imported | set(extra_modules or [])) - BASE_MODULES - project_modules)
    inferred_lines = [IMPORT_TO_DISTRIBUTION.get(name, name) for name in inferred]
    combined = "\n".join([*deps, *inferred_lines])
    unique = list(dict.fromkeys(line.strip() for line in combined.splitlines() if line.strip() and not line.lstrip().startswith("#")))
    return unique, inferred


def _poetry_requirement(name: str, value: object) -> str:
    if isinstance(value, str):
        version = value
    elif isinstance(value, dict):
        version = str(value.get("version", ""))
    else:
        version = ""
    if version in {"", "*"}:
        return name
    if version.startswith(("^", "~")):
        version = ">=" + version[1:]
    constraint = version if version.startswith(("=", "<", ">", "!", "~")) else "==" + version
    return f"{name}{constraint}"


def build_project_image(
    project_root: str | Path,
    run_dir: str | Path,
    *,
    extra_modules: list[str] | None = None,
    base_image: str | None = None,
    python_version: str | None = None,
    progress: Callable[[str, str, str | None], None] | None = None,
) -> tuple[str, list[str]]:
    """Create a non-root dependency image; only dependency metadata enters its build context."""
    root = Path(project_root).resolve()
    run = Path(run_dir).resolve()
    dependencies, inferred_modules = _project_dependencies(root, extra_modules)
    detected_python = python_version or _python_version(root)
    selected_base = base_image or (f"python:{detected_python}-slim" if detected_python else BASE_IMAGE)
    if not base_image and detected_python and _image_python_minor(BASE_IMAGE) == detected_python:
        # Reuse the local non-root runner only when its declared Python minor is an exact match.
        selected_base = BASE_IMAGE
    system_dependencies = _system_dependencies(dependencies)
    digest_source = IMAGE_BUILDER_VERSION + "\n" + selected_base + "\n" + "\n".join(system_dependencies) + "\n" + "\n".join(sorted(dependencies))
    digest = hashlib.sha256(digest_source.encode()).hexdigest()[:16]
    image = f"smarttest-project:{digest}"

    try:
        inspected = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, check=False, timeout=10)
    except subprocess.TimeoutExpired as error:
        raise DependencyImageBuildError("Docker daemon did not answer the dependency-image cache check within 10 seconds.", category="docker_daemon", phase="image_cache_check") from error
    except OSError as error:
        raise DependencyImageBuildError(f"Docker CLI is unavailable during image cache check: {error}", category="docker_daemon", phase="image_cache_check") from error
    if inspected.returncode == 0:
        return image, inferred_modules

    context = run / "runtime" / "image-build"
    if context.exists():
        shutil.rmtree(context)
    context.mkdir(parents=True)
    for source in sorted(root.glob("requirements*.txt")):
        target = context / source.name
        target.write_text(source.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
    inferred = [IMPORT_TO_DISTRIBUTION.get(module, module) for module in inferred_modules]
    pyproject_dependencies = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
        project = data.get("project", {})
        pyproject_dependencies.extend(project.get("dependencies", []))
        for group in project.get("optional-dependencies", {}).values():
            pyproject_dependencies.extend(group)
        poetry = data.get("tool", {}).get("poetry", {})
        for name, value in poetry.get("dependencies", {}).items():
            if name.lower() != "python":
                pyproject_dependencies.append(_poetry_requirement(name, value))
        for group in poetry.get("group", {}).values():
            pyproject_dependencies.extend(
                _poetry_requirement(name, value)
                for name, value in group.get("dependencies", {}).items()
            )
    auto_dependencies = [*pyproject_dependencies, *inferred]
    if auto_dependencies:
        (context / "requirements-auto.txt").write_text("\n".join(auto_dependencies) + "\n", encoding="utf-8")
    dynamic_python = selected_base != BASE_IMAGE
    dockerfile = [f"FROM {selected_base}", "USER root"]
    if system_dependencies:
        dockerfile.append(
            "RUN apt-get update && apt-get install -y --no-install-recommends "
            + " ".join(system_dependencies)
            + " && rm -rf /var/lib/apt/lists/*"
        )
    if dynamic_python:
        minor = tuple(int(part) for part in (detected_python or "3.12").split(".")[:2])
        compatible_pytest = "pytest<8.4 pytest-cov<6" if minor < (3, 10) else "pytest pytest-cov"
        dockerfile.extend([
            "RUN useradd --create-home tester && mkdir -p /tmp/test-results /opt/project-dependencies",
            f"RUN python -m pip install --no-cache-dir {compatible_pytest}",
            "RUN chown -R tester:tester /tmp/test-results /opt/project-dependencies",
        ])
    else:
        dockerfile.append("RUN mkdir -p /opt/project-dependencies && chown tester:tester /opt/project-dependencies")
    dockerfile.extend([
        "ENV PYTHONDONTWRITEBYTECODE=1",
        "ENV PYTHONPATH=/opt/project-dependencies:/app/src:/app",
        "COPY --chown=tester:tester . /tmp/project-requirements/",
        "USER tester",
        ("RUN for requirements_file in /tmp/project-requirements/requirements*.txt; do \\\n"
         "      if [ -f \"$requirements_file\" ] && [ -s \"$requirements_file\" ]; then \\\n"
         "        python -m pip install --target=/opt/project-dependencies --no-cache-dir -r \"$requirements_file\" || exit $?; \\\n"
         "      fi; \\\n"
         "    done\n"),
    ])
    dockerfile_path = context / "Dockerfile"
    dockerfile_path.write_text("\n".join(dockerfile), encoding="utf-8")
    if progress:
        progress("started", f"Construction de l’environnement Python ({len(dependencies)} dépendance(s) détectée(s))", None)
    try:
        result = _docker_build(
            ["docker", "build", "--network=default", "-t", image, "-f", str(dockerfile_path), str(context)],
            timeout=900, label="dependency_image", progress=progress,
        )
    except DependencyImageBuildError as error:
        (run / "runtime" / "image-build.log").write_text(str(error), encoding="utf-8")
        if progress:
            progress("failed", f"Préparation Docker bloquée · {error.category}", str(error)[-1200:])
        raise
    (run / "runtime" / "image-build.log").write_text((result.stdout or "") + "\n" + (result.stderr or ""), encoding="utf-8")
    if progress:
        progress("completed", "Environnement Python construit", None)
    return image, inferred_modules


def build_swe_runner_image(official_image: str, run_dir: str | Path) -> str:
    """Add only SmartTest's non-root pytest runner to an official SWE-bench image."""
    run = Path(run_dir).resolve()
    tag = hashlib.sha256((IMAGE_BUILDER_VERSION + "\n" + official_image + "\n" + "swe-runner-v1").encode()).hexdigest()[:16]
    image = f"smarttest-swe-runner:{tag}"
    try:
        inspected = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, check=False, timeout=10)
    except subprocess.TimeoutExpired as error:
        raise DependencyImageBuildError("Docker daemon did not answer the SWE runner-image cache check within 10 seconds.", category="docker_daemon", phase="image_cache_check") from error
    except OSError as error:
        raise DependencyImageBuildError(f"Docker CLI is unavailable during SWE runner cache check: {error}", category="docker_daemon", phase="image_cache_check") from error
    if inspected.returncode == 0:
        return image
    context = run / "runtime" / "swe-runner-image"
    context.mkdir(parents=True, exist_ok=True)
    dockerfile = context / "Dockerfile"
    dockerfile.write_text(
        f"FROM {official_image}\n"
        "USER root\n"
        "RUN (id tester >/dev/null 2>&1 || useradd --create-home tester) \\\n"
        " && mkdir -p /tmp/test-results /opt/project-dependencies \\\n"
        " && chown -R tester:tester /tmp/test-results /opt/project-dependencies\n"
        "RUN python -c 'import pytest_cov' || python -m pip install --no-cache-dir pytest pytest-cov\n"
        "ENV PYTHONDONTWRITEBYTECODE=1\n"
        "USER tester\n",
        encoding="utf-8",
    )
    build = _docker_build(["docker", "build", "--network=default", "-t", image, "-f", str(dockerfile), str(context)],
                          timeout=1800, label="swe_runner_image")
    (run / "runtime" / "swe-image-build.log").write_text((build.stdout or "") + "\n" + (build.stderr or ""), encoding="utf-8")
    return image
