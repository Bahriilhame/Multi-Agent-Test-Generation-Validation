"""Build a cached, project-specific Python test image from detected dependencies."""

from __future__ import annotations

import ast
import configparser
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
    "pytest_asyncio": "pytest-asyncio",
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
    # Reuse a documented base-runtime version as evidence when no explicit
    # version pin was provided. The project Dockerfile itself is never built.
    for path in sorted(root.glob("Dockerfile*")):
        try:
            match = re.search(r"(?im)^\s*FROM\s+(?:--platform=\S+\s+)?python:(3\.\d+)(?:[.-][^\s]+)?", path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if match:
            candidates.append(match.group(1))
            break
    workflow_versions: list[str] = []
    workflows_dir = root / ".github" / "workflows"
    if workflows_dir.is_dir():
        workflows = sorted(workflows_dir.glob("**/*.yml")) + sorted(workflows_dir.glob("**/*.yaml"))
        for workflow in workflows:
            try:
                content = workflow.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in content.splitlines():
                if re.search(r"(?i)python-version\s*:", line):
                    workflow_versions.extend(re.findall(r"3\.\d+", line))
    if workflow_versions:
        candidates.append(max(workflow_versions, key=lambda value: tuple(map(int, value.split(".")))))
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


def _is_test_dependency_group(name: str) -> bool:
    return bool(re.search(r"(?:^|[-_])(tests?|testing|dev|development|qa|ci)(?:$|[-_])", name.lower()))


def _flatten_dependency_groups(groups: object, roots: list[str] | None = None) -> list[str]:
    """Resolve PEP 735 include-group references without invoking a package manager."""
    if not isinstance(groups, dict):
        return []
    flattened: list[str] = []
    active: set[str] = set()

    def visit(name: str) -> None:
        if name in active:
            return
        active.add(name)
        for item in groups.get(name, []) if isinstance(groups.get(name), list) else []:
            if isinstance(item, str):
                flattened.append(item)
            elif isinstance(item, dict) and isinstance(item.get("include-group"), str):
                visit(item["include-group"])
        active.remove(name)

    for group_name in roots if roots is not None else groups:
        visit(str(group_name))
    return list(dict.fromkeys(flattened))


def _project_dependencies(
    root: Path,
    extra_modules: list[str] | None = None,
    project_intelligence: dict | None = None,
) -> tuple[list[str], list[str]]:
    """Resolve declared and statically imported runtime *and test* dependencies.

    Test imports matter before the baseline (notably imports in conftest files).
    Local project modules and standard-library imports are filtered so they are
    never mistaken for distributions. Documents are never executed as commands.
    """
    requirements: list[Path] = sorted(root.glob("requirements*.txt"))
    deps: list[str] = [path.read_text(encoding="utf-8", errors="replace") for path in requirements]

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
        project = data.get("project", {})
        deps.extend(project.get("dependencies", []))
        for group_name, group in project.get("optional-dependencies", {}).items():
            if _is_test_dependency_group(str(group_name)):
                deps.extend(group)
        poetry = data.get("tool", {}).get("poetry", {})
        for name, value in poetry.get("dependencies", {}).items():
            if name.lower() == "python":
                continue
            deps.append(_poetry_requirement(name, value))
        for group_name, group in poetry.get("group", {}).items():
            if not _is_test_dependency_group(str(group_name)):
                continue
            for name, value in group.get("dependencies", {}).items():
                deps.append(_poetry_requirement(name, value))
        # PEP 735 is used by modern uv/PDM projects and is not represented by
        # PEP 621 optional-dependencies. Install declared groups in the isolated
        # test image, preserving their version constraints.
        dependency_groups = data.get("dependency-groups", {})
        if isinstance(dependency_groups, dict):
            selected_groups = [str(name) for name in dependency_groups if _is_test_dependency_group(str(name))]
            deps.extend(_flatten_dependency_groups(dependency_groups, selected_groups))
        pdm = data.get("tool", {}).get("pdm", {})
        for group in pdm.get("dev-dependencies", {}).values() if isinstance(pdm.get("dev-dependencies"), dict) else []:
            if isinstance(group, list):
                deps.extend(str(item) for item in group if isinstance(item, str))

    pipfile = root / "Pipfile"
    if pipfile.is_file():
        try:
            pip_data = tomllib.loads(pipfile.read_text(encoding="utf-8", errors="replace"))
            for section in ("packages", "dev-packages"):
                packages = pip_data.get(section, {})
                if isinstance(packages, dict):
                    for name, spec in packages.items():
                        if isinstance(spec, str) and spec not in {"*", ""}:
                            deps.append(f"{name}{spec if spec.startswith(("=", "<", ">", "!", "~")) else "==" + spec}")
                        elif isinstance(spec, dict):
                            version = spec.get("version", "")
                            deps.append(f"{name}{version if str(version).startswith(("=", "<", ">", "!", "~")) else "==" + str(version)}" if version else name)
                        else:
                            deps.append(name)
        except (OSError, tomllib.TOMLDecodeError):
            pass

    # setup.cfg is parseable without executing setup.py. Never import or run
    # setup.py while inspecting an untrusted project.
    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        parser = configparser.ConfigParser()
        try:
            parser.read_string(setup_cfg.read_text(encoding="utf-8", errors="replace"))
            deps.extend(parser.get("options", "install_requires", fallback="").splitlines())
            extras = parser.items("options.extras_require") if parser.has_section("options.extras_require") else []
            for group_name, values in extras:
                if _is_test_dependency_group(group_name):
                    deps.extend(values.splitlines())
        except (OSError, configparser.Error):
            pass

    project_modules: set[str] = set()
    runtime_imported: set[str] = set()
    test_imported: set[str] = set()
    if project_intelligence:
        architecture = project_intelligence.get("architecture", {})
        for item in architecture.get("modules", []):
            relative = Path(item.get("file", ""))
            if relative.name:
                project_modules.add(relative.stem)
                project_modules.update(part for part in relative.parent.parts if part.isidentifier())
        dependencies_info = project_intelligence.get("dependencies", {})
        runtime_imported.update(dependencies_info.get("runtime_import_roots", []))
        test_imported.update(dependencies_info.get("test_import_roots", []))
        test_imported.update(project_intelligence.get("test_environment", {}).get("declared_pytest_plugins", []))
        for candidate in project_intelligence.get("environment_preparation", {}).get("configuration_candidates", []):
            scheme = str(candidate.get("scheme", "")).lower()
            if scheme == "sqlite+aiosqlite":
                test_imported.add("aiosqlite")
            elif "+" in scheme:
                # Driver packages are part of the test runner even when the
                # fixture reaches them indirectly through SQLAlchemy.
                test_imported.add(scheme.split("+", 1)[1])
    else:
        python_paths = [path for path in root.rglob("*.py") if path.is_file()]
        for path in python_paths:
            relative = path.relative_to(root)
            if any(part in {".git", ".venv", "venv", "__pycache__", "node_modules", ".tox", ".mypy_cache", "site-packages", "build", "dist"} for part in relative.parts):
                continue
            project_modules.add(path.stem)
            project_modules.update(part for part in relative.parent.parts if part.isidentifier())
        for path in python_paths:
            relative = path.relative_to(root)
            if any(part in {".git", ".venv", "venv", "__pycache__", "node_modules", ".tox", ".mypy_cache", "site-packages", "build", "dist"} for part in relative.parts):
                continue
            is_test_context = "tests" in relative.parts or "test" in relative.parts or path.name.startswith("test_") or path.name == "conftest.py"
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError):
                continue
            imported = test_imported if is_test_context else runtime_imported
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
    local_test_names = {"tests", "test", "conftest", "smarttest_generated"}
    inferred_runtime = sorted(runtime_imported - BASE_MODULES - project_modules - local_test_names)
    inferred_test = sorted(test_imported - BASE_MODULES - project_modules - local_test_names)
    inferred = sorted((set(inferred_runtime) | set(inferred_test) | set(extra_modules or [])) - BASE_MODULES - project_modules)
    declared_names = set()
    for line in "\n".join(deps).splitlines():
        match = re.match(r"\s*([A-Za-z0-9_.-]+)", line)
        if match and not line.lstrip().startswith(("-", "#")):
            declared_names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    inferred_lines = []
    for module in inferred:
        distribution = IMPORT_TO_DISTRIBUTION.get(module, module)
        normalized = re.sub(r"[-_.]+", "-", distribution).lower()
        if normalized not in declared_names:
            inferred_lines.append(distribution)
    combined = "\n".join([*deps, *inferred_lines])
    unique = list(dict.fromkeys(line.strip() for line in combined.splitlines() if line.strip() and not line.lstrip().startswith("#")))
    return _pin_from_supported_lockfile(root, unique), inferred


def _pin_from_supported_lockfile(root: Path, requirements: list[str]) -> list[str]:
    """Apply unambiguous direct-package versions from uv/Poetry lock metadata.

    This intentionally leaves transitive pins and platform/marker variants to
    the package resolver instead of guessing between multiple lock records.
    """
    records: dict[str, set[str]] = {}
    for filename in ("uv.lock", "poetry.lock"):
        path = root / filename
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        packages = data.get("package", [])
        if isinstance(packages, list):
            for package in packages:
                if isinstance(package, dict) and package.get("name") and package.get("version"):
                    name = re.sub(r"[-_.]+", "-", str(package["name"])).lower()
                    records.setdefault(name, set()).add(str(package["version"]))
    if not records:
        return requirements
    try:
        from packaging.requirements import Requirement
    except ImportError:
        return requirements
    resolved = []
    for line in requirements:
        try:
            requirement = Requirement(line)
        except Exception:
            resolved.append(line)
            continue
        versions = records.get(re.sub(r"[-_.]+", "-", requirement.name).lower(), set())
        if len(versions) != 1 or requirement.url:
            resolved.append(line)
            continue
        suffix = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
        marker = f"; {requirement.marker}" if requirement.marker else ""
        resolved.append(f"{requirement.name}{suffix}=={next(iter(versions))}{marker}")
    return list(dict.fromkeys(resolved))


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
    project_intelligence: dict | None = None,
    progress: Callable[[str, str, str | None], None] | None = None,
) -> tuple[str, list[str]]:
    """Create a non-root dependency image; only dependency metadata enters its build context."""
    root = Path(project_root).resolve()
    run = Path(run_dir).resolve()
    dependencies, inferred_modules = _project_dependencies(root, extra_modules, project_intelligence)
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
        for group_name, group in project.get("optional-dependencies", {}).items():
            if _is_test_dependency_group(str(group_name)):
                pyproject_dependencies.extend(group)
        poetry = data.get("tool", {}).get("poetry", {})
        for name, value in poetry.get("dependencies", {}).items():
            if name.lower() != "python":
                pyproject_dependencies.append(_poetry_requirement(name, value))
        for group_name, group in poetry.get("group", {}).items():
            if not _is_test_dependency_group(str(group_name)):
                continue
            pyproject_dependencies.extend(
                _poetry_requirement(name, value)
                for name, value in group.get("dependencies", {}).items()
            )
        dependency_groups = data.get("dependency-groups", {})
        if isinstance(dependency_groups, dict):
            selected_groups = [str(name) for name in dependency_groups if _is_test_dependency_group(str(name))]
            pyproject_dependencies.extend(_flatten_dependency_groups(dependency_groups, selected_groups))
        pdm = data.get("tool", {}).get("pdm", {})
        pdm_groups = pdm.get("dev-dependencies", {})
        if isinstance(pdm_groups, dict):
            pyproject_dependencies.extend(str(item) for group in pdm_groups.values() if isinstance(group, list) for item in group)
    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        parser = configparser.ConfigParser()
        try:
            parser.read_string(setup_cfg.read_text(encoding="utf-8", errors="replace"))
            pyproject_dependencies.extend(parser.get("options", "install_requires", fallback="").splitlines())
            if parser.has_section("options.extras_require"):
                pyproject_dependencies.extend(
                    value for group_name, values in parser.items("options.extras_require")
                    if _is_test_dependency_group(group_name) for value in values.splitlines()
                )
        except (OSError, configparser.Error):
            pass
    pipfile = root / "Pipfile"
    if pipfile.is_file():
        try:
            pip_data = tomllib.loads(pipfile.read_text(encoding="utf-8", errors="replace"))
            for section in ("packages", "dev-packages"):
                for name, spec in pip_data.get(section, {}).items():
                    if isinstance(spec, str) and spec not in {"", "*"}:
                        pyproject_dependencies.append(f"{name}{spec if spec.startswith(("=", "<", ">", "!", "~")) else "==" + spec}")
                    elif isinstance(spec, dict) and spec.get("version"):
                        version = str(spec["version"])
                        pyproject_dependencies.append(f"{name}{version if version.startswith(("=", "<", ">", "!", "~")) else "==" + version}")
                    else:
                        pyproject_dependencies.append(name)
        except (OSError, tomllib.TOMLDecodeError):
            pass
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
