"""Disposable Docker execution for arbitrary Python project snapshots."""

from __future__ import annotations

import ast
import copy
import json
import fnmatch
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import uuid
from pathlib import Path
from typing import Any

from adapters.base import IGNORED_DIRS
from tools.agent_contracts import extract_test_types
from sandbox.dependency_image import DependencyImageBuildError, _docker_build

EXCLUDED_FILES = {".env", ".env.local", ".env.production", "secrets.json", "id_rsa", ".npmrc", ".pypirc", "credentials", "credentials.json"}


def ensure_runner_image(image: str = "smarttest-runner:latest") -> None:
    """Build the platform's reusable base image once when Docker lacks it."""
    try:
        available = subprocess.run(["docker", "image", "inspect", image], check=False, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired as error:
        raise DependencyImageBuildError("Docker daemon did not answer the runner-image cache check within 10 seconds.", category="docker_daemon", phase="image_cache_check") from error
    except OSError as error:
        raise DependencyImageBuildError(f"Docker CLI is unavailable during runner-image cache check: {error}", category="docker_daemon", phase="image_cache_check") from error
    if available.returncode == 0:
        return
    dockerfile = Path(__file__).resolve().parent / "runner" / "Dockerfile"
    _docker_build(["docker", "build", "-t", image, "-f", str(dockerfile), str(dockerfile.parent)],
                  timeout=600, label="base_runner_image")


def _copy_project(source: Path, destination: Path, excluded_root: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    platform_experiment_output = source / "experiments"
    exclude_platform_runs = platform_experiment_output.is_dir() and excluded_root.resolve().is_relative_to(platform_experiment_output.resolve())
    for current, dirs, files in os.walk(source, followlinks=False):
        current_path = Path(current)
        dirs[:] = [
            name for name in dirs
            if name not in IGNORED_DIRS
            and not (exclude_platform_runs and current_path == source and name == "experiments")
            and not (current_path / name).is_symlink()
            and not (current_path / name).resolve().is_relative_to(excluded_root)
        ]
        rel = current_path.relative_to(source)
        target_dir = destination / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            src = current_path / name
            if src.is_symlink() or name.lower() in EXCLUDED_FILES or name.startswith(".env.") or src.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
                continue
            try:
                shutil.copy2(src, target_dir / name)
            except OSError as error:
                raise RuntimeError(f"Unable to stage project file {src}: {error}") from error


def run_in_docker(
    project_root: str | Path,
    run_dir: str | Path,
    generated_tests: str,
    *,
    timeout_seconds: int = 120,
    image: str = "smarttest-runner:latest",
    deduplicate_against_project_tests: bool = True,
) -> dict[str, Any]:
    """Run existing and generated tests in a constrained, offline container.

    The user's project is copied to a disposable staging directory with symlinks,
    Git metadata, virtualenvs and common secret files excluded. Docker is the only
    process that executes that snapshot; no project Python code is imported here.
    """
    root = Path(project_root).expanduser().resolve()
    run = Path(run_dir).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(root)
    if timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive number")
    run.mkdir(parents=True, exist_ok=True)
    app = run / "runtime" / "app"
    results = run / "runtime" / "results"
    if app.exists():
        shutil.rmtree(app)
    if results.exists():
        shutil.rmtree(results)
    app.parent.mkdir(parents=True, exist_ok=True)
    _copy_project(root, app, run)
    # Scratch targets used by conventional Flask instance_path layouts.
    (app / "instance").mkdir(exist_ok=True)
    (app / "src" / "instance").mkdir(parents=True, exist_ok=True)

    pytest_config_source = next(
        (app / name for name in ("pytest.toml", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg") if (app / name).is_file()),
        None,
    )
    pytest_config_name = pytest_config_source.name if pytest_config_source else None
    pytest_config_contents = pytest_config_source.read_bytes() if pytest_config_source else b""
    pytest_config_text = pytest_config_contents.decode("utf-8", errors="replace")

    # Inventory the project snapshot before adding this run's candidate.
    # Directory/name conventions do not prove that a user accepted or applied
    # a proposal, so report only the preexisting generated-directory location.
    existing_test_files = _project_test_files(app, pytest_config_text)
    preexisting_generated_files = [
        path for path in existing_test_files
        if "smarttest_generated" in {part.lower() for part in path.relative_to(app).parts}
        and _file_contains_test_functions(path)
    ]
    project_test_files = [
        path for path in existing_test_files
        if "smarttest_generated" not in {part.lower() for part in path.relative_to(app).parts}
    ]
    empty_generated_files = [
        path for path in existing_test_files
        if "smarttest_generated" in {part.lower() for part in path.relative_to(app).parts}
        and not _file_contains_test_functions(path)
    ]
    project_test_files_detected = len(existing_test_files)

    generated_dir = app / "tests" / "smarttest_generated"
    generated_dir.mkdir(parents=True, exist_ok=True)
    generated_file_name = f"test_smarttest_ai_{uuid.uuid4().hex[:10]}.py"
    generated_file = generated_dir / generated_file_name
    duplicate_sources = [
        path.read_text(encoding="utf-8", errors="replace") for path in preexisting_generated_files
    ]
    if deduplicate_against_project_tests:
        duplicate_sources = [
            path.read_text(encoding="utf-8", errors="replace") for path in existing_test_files
        ]
    generated_tests, duplicate_generated_tests = _remove_existing_test_duplicates(
        generated_tests,
        duplicate_sources,
    )
    generated_file.write_text(generated_tests.rstrip() + "\n", encoding="utf-8")
    generated_types = extract_test_types(generated_tests)
    results.mkdir(parents=True)
    coverage_config = app / ".smarttest-coverage.ini"
    coverage_config.write_text(
        "[run]\nsource = /app\nbranch = True\nomit =\n    */tests/*\n    */test_*.py\n    */smarttest_generated/*\n    */conftest.py\n",
        encoding="utf-8",
    )
    junit_report = results / "pytest.xml"

    # Keep pytest's active configuration off the project bind mount. Windows
    # Docker Desktop can report EIO while pytest stats a valid config file
    # through a nested bind mount. Copying the exact config into the container
    # tmpfs preserves its contents while making discovery independent of that
    # mount. --rootdir keeps all relative pytest paths anchored at /app.
    pytest_config_path = (
        f"/tmp/test-results/pytest-config/{pytest_config_name}"
        if pytest_config_name else "/dev/null"
    )

    if image == "smarttest-runner:latest":
        ensure_runner_image(image)
    else:
        try:
            available = subprocess.run(["docker", "image", "inspect", image], check=False, capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Docker daemon did not answer the selected runner-image check within 10 seconds.") from error
        if available.returncode:
            raise RuntimeError(f"Docker image {image!r} is not built. Build it first with dependencies, pytest and pytest-cov.")

    # Keep the durable artifact copy under the run directory, but bind-mount a
    # disposable copy from a short host path. Docker Desktop's Windows file
    # sharing can fail on otherwise valid nested paths; the short copy avoids
    # that known failure mode without treating path length as the only cause.
    configured_staging_root = os.environ.get("SMARTTEST_DOCKER_STAGING_DIR")
    staging_base = Path(configured_staging_root).expanduser() if configured_staging_root else Path(tempfile.gettempdir()) / "smarttest-docker"
    try:
        staging_base.mkdir(parents=True, exist_ok=True)
        staging_root = Path(tempfile.mkdtemp(prefix="st_", dir=staging_base))
        mount_app = staging_root / "app"
        shutil.copytree(app, mount_app, symlinks=False)
    except OSError as error:
        if "staging_root" in locals():
            shutil.rmtree(staging_root, ignore_errors=True)
        raise RuntimeError(f"Unable to prepare the isolated Docker staging copy under {staging_base}: {error}") from error
    if "," in str(mount_app) or "," in str(results):
        shutil.rmtree(staging_root, ignore_errors=True)
        raise ValueError("Docker bind mount paths cannot contain commas.")

    pytest_args = [
        "python", "-m", "pytest", "/app", "-v", "-p", "no:cacheprovider",
        "-o", "markers=smarttest_unit: SmartTest-AI unit test\n    smarttest_integration: SmartTest-AI integration test",
        f"--junitxml=/tmp/test-results/pytest.xml",
        "--cov=/app", "--cov-config=/app/.smarttest-coverage.ini", "--cov-branch", "--cov-report=json:/tmp/test-results/coverage.json",
        "--cov-report=term-missing",
    ]
    pytest_args[4:4] = ["-c", pytest_config_path, "--rootdir=/app"]
    test_script = "ulimit -f 16384; exec " + shlex.join(pytest_args) + " > /tmp/test-results/runner.log 2>&1"
    supervisor_script = (
        "mkdir -m 700 /tmp/.smarttest-control; "
        "while [ ! -f /tmp/.smarttest-control/start ]; do sleep 0.1; done; "
        "su tester -s /bin/sh -c " + shlex.quote(test_script)
        + "; status=$?; printf '%s' \"$status\" > /tmp/.smarttest-control/status; sleep 3600"
    )
    command = [
        "docker", "run", "-d", "--name", "smarttest-" + uuid.uuid4().hex[:12], "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--security-opt", "no-new-privileges",
        "--user", "0:0", "--pids-limit", "64", "--memory", "1g", "--cpus", "1",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m,mode=1777",
        "--tmpfs", "/tmp/test-results:rw,noexec,nosuid,size=256m,mode=1777",
        "--mount", f"type=bind,source={mount_app},target=/app,readonly",
        # Common flat and src-layout Flask instance paths are isolated scratch filesystems.
        "--tmpfs", "/app/instance:rw,noexec,nosuid,size=128m,mode=1777",
        "--tmpfs", "/app/src/instance:rw,noexec,nosuid,size=128m,mode=1777",
        # Support both flat repositories and the standard setuptools ``src/`` layout.
        # Keep the auto-built image's dependency target on PYTHONPATH as well.
        "-e", "PYTHONPATH=/opt/project-dependencies:/app/src:/app",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTEST_ADDOPTS=-p no:cacheprovider",
        "-e", "COVERAGE_FILE=/tmp/test-results/.coverage",
        image, "sh", "-c", supervisor_script,
    ]
    started = time.perf_counter()
    container_name = command[command.index("--name") + 1]
    def docker_command(*args, **kwargs):
        try:
            return subprocess.run(*args, **kwargs)
        except OSError:
            return None

    container_started = False
    timed_out = False
    startup_failed = False
    output = ""
    exit_code = 125
    try:
        launched = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        container_started = launched.returncode == 0
        if not container_started:
            output = (launched.stdout + "\n" + launched.stderr)[-20000:]
            exit_code = launched.returncode or 125
        else:
            if pytest_config_source is not None:
                # docker cp to a nested tmpfs path is not reliable with Docker
                # Desktop: the daemon may resolve the container's writable
                # layer before seeing the mounted tmpfs. Create and stream the
                # file from inside the already-started container instead.
                config_parent = "/tmp/test-results/pytest-config"
                write_config = subprocess.run(
                    ["docker", "exec", "-i", container_name, "sh", "-c",
                     f"mkdir -p {shlex.quote(config_parent)} && cat > {shlex.quote(pytest_config_path)}"],
                    input=pytest_config_contents, check=False, capture_output=True, timeout=20,
                )
                readable = subprocess.run(
                    ["docker", "exec", container_name, "chmod", "a+r", pytest_config_path],
                    check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                ) if write_config.returncode == 0 else write_config
                if write_config.returncode != 0 or readable.returncode != 0:
                    output = (
                        "Unable to stage the project's pytest configuration into the isolated runner tmpfs: "
                        + _docker_error_text(write_config, readable)[-4000:]
                    )
                    exit_code = 125
                    startup_failed = True
                else:
                    started_gate = subprocess.run(
                        ["docker", "exec", container_name, "touch", "/tmp/.smarttest-control/start"],
                        check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                    )
                    if started_gate.returncode != 0:
                        output = "Unable to start pytest after staging its configuration: " + (started_gate.stderr or started_gate.stdout or "unknown docker exec error")[-4000:]
                        exit_code = 125
                        startup_failed = True
            else:
                started_gate = subprocess.run(
                    ["docker", "exec", container_name, "touch", "/tmp/.smarttest-control/start"],
                    check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                )
                if started_gate.returncode != 0:
                    output = "Unable to start pytest in the isolated runner: " + (started_gate.stderr or started_gate.stdout or "unknown docker exec error")[-4000:]
                    exit_code = 125
                    startup_failed = True
            if startup_failed:
                deadline = time.monotonic()
                completed = True
            else:
                deadline = time.monotonic() + timeout_seconds
                completed = False
            while time.monotonic() < deadline:
                check = subprocess.run(["docker", "exec", container_name, "test", "-f", "/tmp/.smarttest-control/status"], check=False, capture_output=True, timeout=10)
                if check.returncode == 0:
                    completed = True
                    break
                time.sleep(0.5)
            timed_out = not completed
            status = subprocess.run(["docker", "exec", container_name, "cat", "/tmp/.smarttest-control/status"], check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            exit_code = int(status.stdout.strip()) if completed and status.returncode == 0 and status.stdout.strip().isdigit() else 124 if timed_out else 125
            if timed_out:
                output = f"Timeout after {timeout_seconds}s"
    except (OSError, subprocess.TimeoutExpired) as error:
        output = f"Docker runner startup/monitor error: {type(error).__name__}: {error}"[-20000:]
        exit_code = 124 if isinstance(error, subprocess.TimeoutExpired) else 125
        timed_out = isinstance(error, subprocess.TimeoutExpired)
    finally:
        try:
            if container_started:
                _export_container_results(container_name, results, docker_command)
            if container_started and not output:
                runner_log = results / "runner.log"
                output = runner_log.read_text(encoding="utf-8", errors="replace")[-20000:] if runner_log.is_file() else "Docker runner completed without a readable pytest log."
        finally:
            try:
                subprocess.run(["docker", "rm", "-f", container_name], check=False, capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                shutil.rmtree(staging_root, ignore_errors=True)
    duration = round(time.perf_counter() - started, 3)
    (run / "logs").mkdir(exist_ok=True)
    (run / "logs" / "pytest-docker.txt").write_text(output, encoding="utf-8")
    if junit_report.is_file():
        shutil.copy2(junit_report, run / "logs" / "pytest.xml")
    report_path = results / "coverage.json"
    try:
        coverage = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else None
    except (OSError, json.JSONDecodeError):
        coverage = None
    junit_metrics = _pytest_metrics(junit_report, generated_file_name=generated_file_name)
    collected_match = re.search(r"collected\s+(\d+)\s+items?", output, re.IGNORECASE)
    collected_count = int(collected_match.group(1)) if collected_match else (junit_metrics or {}).get("collected", 0)
    result = {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "collected": collected_count,
        "passed": (junit_metrics or {}).get("passed", _summary_count(output, "passed")),
        "failed": (junit_metrics or {}).get("failed", _summary_count(output, "failed")),
        "errors": (junit_metrics or {}).get("errors", _summary_count(output, "error")),
        "skipped": (junit_metrics or {}).get("skipped", 0),
        "generated_skipped": (junit_metrics or {}).get("generated_skipped", 0),
        "generated_passed": (junit_metrics or {}).get("generated_passed", len(_generated_test_names(output, "PASSED", generated_file_name))),
        "generated_failed": (junit_metrics or {}).get("generated_failed", len(_generated_test_names(output, "FAILED|ERROR", generated_file_name))),
        "generated_passed_tests": (junit_metrics or {}).get("generated_passed_tests", _generated_test_names(output, "PASSED", generated_file_name)),
        "generated_failed_tests": (junit_metrics or {}).get("generated_failed_tests", _generated_test_names(output, "FAILED|ERROR", generated_file_name)),
        "failure_details": _failure_details(output),
        "test_failures": _pytest_test_failures(junit_report, generated_file_name=generated_file_name),
        "test_cases": _pytest_test_cases(junit_report, generated_file_name=generated_file_name, generated_test_types=generated_types),
        "generated_test_types": generated_types,
        "generated_test_file_name": generated_file_name,
        "generated_test_files": [generated_file_name],
        "duplicate_generated_tests_skipped": duplicate_generated_tests,
        "duplicate_check_scope": "project_and_preexisting_generated" if deduplicate_against_project_tests else "preexisting_generated_only",
        "existing_project_test_files": [path.relative_to(app).as_posix() for path in project_test_files],
        "preexisting_generated_test_files": [path.relative_to(app).as_posix() for path in preexisting_generated_files],
        "empty_generated_test_files": [path.relative_to(app).as_posix() for path in empty_generated_files],
        "pytest_config_source": pytest_config_name,
        "pytest_config_container_path": pytest_config_path,
        "docker_staging": "short_temporary_copy",
        "docker_staging_root": str(staging_base),
        "project_test_files_detected": project_test_files_detected,
        "missing_dependencies": sorted(set(re.findall(r"No module named ['\"]([^'\"]+)['\"]", output))),
        "duration_seconds": duration,
        "output": output,
        "coverage": coverage,
        "container_policy": {
            "network": "none", "root_filesystem": "read-only", "capabilities": "all dropped except SETUID/SETGID for tester privilege drop",
            "no_new_privileges": True, "memory": "1g", "cpus": 1, "pids": 64, "user": "tester (root supervisor, capabilities dropped)",
            "project_mount": "read-only except isolated tmpfs at /app/instance and /app/src/instance", "results_mount": "256 MiB noexec tmpfs exported with docker cp",
        },
    }
    config_mount_io_error = bool(re.search(
        r"OSError:\s*\[Errno\s+5\].*Input/output error.*(?:pytest\.toml|pytest\.ini|pyproject\.toml|tox\.ini|setup\.cfg)",
        output, re.IGNORECASE | re.DOTALL,
    ))
    if config_mount_io_error:
        result["runner_failure_phase"] = "pytest_configuration_mount"
        result["runner_failure_category"] = "docker_bind_mount_io"
    result["execution_status"] = (
        "timeout" if timed_out else
        "runner_error" if config_mount_io_error or exit_code == 125 else
        "environment_error" if result["missing_dependencies"] else
        "collection_error" if collected_count == 0 and result["project_test_files_detected"] > 0 and (result["errors"] or exit_code != 0) else
        "no_tests_collected" if collected_count == 0 and exit_code == 5 else
        "passed" if exit_code == 0 and result["failed"] == 0 and result["errors"] == 0 else
        "completed_with_failures"
    )
    (run / "logs" / "execution-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _project_test_files(project_root: Path, config_text: str = "") -> list[Path]:
    """List existing pytest modules, including tests applied by prior SmartTest runs."""
    patterns = ["test_*.py", "*_test.py"]
    configured = re.search(r"(?m)^\s*python_files\s*=\s*(.+)$", config_text)
    if configured:
        value = configured.group(1).strip()
        custom = re.findall(r"[\"']([^\"']+)[\"']", value) if "[" in value else value.split()
        if custom:
            patterns = custom
    found: list[Path] = []
    for current, dirs, files in os.walk(project_root, followlinks=False):
        dirs[:] = [name for name in dirs if name not in IGNORED_DIRS]
        in_test_directory = any(part.lower() in {"test", "tests"} for part in Path(current).relative_to(project_root).parts)
        found.extend(
            Path(current) / name for name in files
            if name.endswith(".py") and name != "conftest.py"
            and (in_test_directory or any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns))
        )
    return sorted(found)


def _project_test_file_count(project_root: Path, config_text: str = "") -> int:
    """Count project and previously applied tests, excluding this run's candidate."""
    return len(_project_test_files(project_root, config_text))


def _file_contains_test_functions(path: Path) -> bool:
    try:
        return any(_test_functions(ast.parse(path.read_text(encoding="utf-8", errors="replace"))))
    except (OSError, SyntaxError):
        return False


def _docker_error_text(*results: Any) -> str:
    for result in results:
        for value in (getattr(result, "stderr", ""), getattr(result, "stdout", "")):
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            if value:
                return str(value).strip()
    return "unknown Docker staging error"


def _test_function_fingerprint(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: str) -> str:
    normalized = copy.deepcopy(node)
    normalized.name = "__smarttest_test__"
    normalized.decorator_list = [
        decorator for decorator in normalized.decorator_list
        if not ("pytest.mark.smarttest_unit" in ast.unparse(decorator)
                or "pytest.mark.smarttest_integration" in ast.unparse(decorator))
    ]
    return f"{scope}:{ast.dump(normalized, include_attributes=False)}"


def _test_functions(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            yield tree.body, node, "module"
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    yield node.body, child, f"class:{node.name}"


def _remove_existing_test_duplicates(
    candidate: str, existing_test_sources: list[str],
) -> tuple[str, list[str]]:
    """Drop exact repeated tests from the project snapshot, never edit prior files."""
    try:
        candidate_tree = ast.parse(candidate)
    except SyntaxError:
        return candidate, []
    known: set[str] = set()
    for source in existing_test_sources:
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        known.update(_test_function_fingerprint(node, scope) for _body, node, scope in _test_functions(tree))

    removed: list[str] = []
    for body, node, scope in list(_test_functions(candidate_tree)):
        fingerprint = _test_function_fingerprint(node, scope)
        if fingerprint in known:
            body.remove(node)
            removed.append(node.name)
        else:
            known.add(fingerprint)
    if not removed:
        return candidate, []
    return ast.unparse(ast.fix_missing_locations(candidate_tree)) + "\n", sorted(removed)


def _export_container_results(container: str, destination: Path, run=subprocess.run) -> None:
    """Read a small allow-list of regular files from the bounded test tmpfs."""
    allowed = {"pytest.xml", "coverage.json", ".coverage", "runner.log"}
    destination.mkdir(parents=True, exist_ok=True)
    reader = (
        "import os,stat,sys; p=sys.argv[1]; "
        "fd=os.open(p,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)); "
        "st=os.fstat(fd); "
        "(stat.S_ISREG(st.st_mode) and st.st_size<=16777216) or sys.exit(4); "
        "f=os.fdopen(fd,'rb'); d=f.read(16777217); "
        "len(d)<=16777216 or sys.exit(5); sys.stdout.buffer.write(d)"
    )
    for name in sorted(allowed):
        try:
            exported = run(["docker", "exec", container, "python", "-c", reader, f"/tmp/test-results/{name}"], check=False, capture_output=True, timeout=20)
            data = exported.stdout if exported is not None else b""
            if isinstance(data, str):
                data = data.encode("utf-8")
            if exported is not None and exported.returncode == 0 and len(data) <= 16 * 1024 * 1024:
                (destination / name).write_bytes(data)
        except (OSError, subprocess.TimeoutExpired):
            continue


def _summary_count(output: str, name: str) -> int:
    noun = "errors?" if name == "error" else re.escape(name)
    found = re.findall(rf"\b(\d+)\s+{noun}\b", output.lower())
    return int(found[-1]) if found else 0


def _generated_test_names(output: str, outcome: str, generated_file_name: str = "test_generated.py") -> list[str]:
    filename_pattern = re.escape(generated_file_name) if generated_file_name else r"[\w-]+\.py"
    matches = re.findall(
        rf"(?m)^.*?{filename_pattern}::([^\s]+)\s+(?:{outcome})\b",
        output,
    )
    return sorted({name.split("[", 1)[0] for name in matches})


def _failure_details(output: str) -> str:
    sections = []
    for title in ("ERRORS", "FAILURES"):
        match = re.search(rf"=+ {title} =+\s*(.*?)(?=\n=+ (?:ERRORS|FAILURES|tests coverage|short test summary)|\Z)", output, re.DOTALL)
        if match and match.group(1).strip():
            sections.append(f"================ {title} ================\n{match.group(1).strip()}")
    return "\n\n".join(sections)


def _pytest_test_failures(report_path: Path, *, generated_file_name: str | None = None) -> list[dict[str, Any]]:
    """Read every failing/error testcase, including fixture setup errors, from JUnit XML."""
    if not report_path.is_file():
        return []
    try:
        root = ET.parse(report_path).getroot()
    except (ET.ParseError, OSError):
        return []
    failures = []
    for case in root.iter("testcase"):
        result = next((child for child in case if child.tag in {"failure", "error"}), None)
        if result is None:
            continue
        detail = (result.attrib.get("message", "") + "\n" + (result.text or "")).strip()[-4000:]
        phase = _pytest_failure_phase(detail, result.tag, case.attrib.get("name", ""))
        failures.append({
            "name": case.attrib.get("name", "unknown"),
            "classname": case.attrib.get("classname", ""),
            "file": case.attrib.get("file", ""),
            "outcome": result.tag,
            "phase": phase,
            "category": _pytest_failure_category(detail, phase),
            "generated": bool(
                (generated_file_name and (
                    Path(case.attrib.get("file", "")).name == generated_file_name
                    or case.attrib.get("classname", "").endswith(Path(generated_file_name).stem)
                ))
                or "smarttest_generated" in (case.attrib.get("classname", "") + "/" + case.attrib.get("file", ""))
            ),
            "detail": detail,
        })
    return failures


def _pytest_test_cases(report_path: Path, *, generated_file_name: str | None = None, generated_test_types: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Return real per-case outcomes and durations from pytest's JUnit report."""
    if not report_path.is_file():
        return []
    try:
        root = ET.parse(report_path).getroot()
    except (ET.ParseError, OSError):
        return []
    cases = []
    for case in root.iter("testcase"):
        issue = next((child for child in case if child.tag in {"failure", "error", "skipped"}), None)
        status = "skipped" if issue is not None and issue.tag == "skipped" else "failed" if issue is not None else "passed"
        name = case.attrib.get("name", "unknown")
        try:
            duration = max(0.0, float(case.attrib.get("time", 0) or 0))
        except (TypeError, ValueError):
            duration = 0.0
        message = ((issue.attrib.get("message", "") + "\n" + (issue.text or "")).strip()[-6000:] if issue is not None and issue.tag != "skipped" else (issue.attrib.get("message", "") if issue is not None else ""))
        phase = _pytest_failure_phase(message, issue.tag if issue is not None else "", name)
        cases.append({
            "name": name,
            "classname": case.attrib.get("classname", ""),
            "file": case.attrib.get("file", ""),
            "status": status,
            "phase": phase if issue is not None else "call",
            "failure_category": _pytest_failure_category(message, phase) if issue is not None else None,
            "duration_seconds": round(duration, 4),
            "generated": bool(generated_file_name and (
                Path(case.attrib.get("file", "")).name == generated_file_name
                or case.attrib.get("classname", "").endswith(Path(generated_file_name).stem)
            )),
            "test_type": _test_case_type(case, generated_file_name, generated_test_types or {}),
            "message": message,
        })
    return cases


def _pytest_failure_phase(detail: str, outcome: str, name: str = "") -> str:
    text = f"{name}\n{detail}".lower()
    if "during collection" in text or "error collecting" in text or "import file mismatch" in text or "collection error" in text:
        return "collection"
    if "during teardown" in text or "teardown" in text and outcome == "error":
        return "teardown"
    if "during setup" in text or "fixture '" in text or "fixture \"" in text or "setup error" in text or "setup of" in text:
        return "setup"
    if outcome == "failure":
        return "call"
    if outcome == "skipped":
        return "skip"
    if outcome == "error":
        return "setup_or_call_unresolved"
    return "unknown"


def _pytest_failure_category(detail: str, phase: str) -> str:
    text = detail.lower()
    if "no module named" in text or "modulenotfounderror" in text or "importerror" in text:
        return "dependency"
    if "docker" in text or "runner startup" in text or "permission denied" in text:
        return "environment"
    if phase == "setup" and "fixture" in text:
        return "fixture_setup"
    if phase in {"collection", "setup", "call", "teardown"}:
        return "test_or_project_behavior"
    return "unresolved"


def _test_case_type(case: ET.Element, generated_file_name: str | None, test_types: dict[str, str]) -> str:
    generated = bool(generated_file_name and (
        Path(case.attrib.get("file", "")).name == generated_file_name
        or case.attrib.get("classname", "").endswith(Path(generated_file_name).stem)
    ))
    if not generated:
        return "unclassified"
    name = case.attrib.get("name", "").split("[", 1)[0]
    classname = case.attrib.get("classname", "").rsplit(".", 1)[-1]
    return test_types.get(f"{classname}::{name}", test_types.get(name, "unclassified"))


def _pytest_metrics(report_path: Path, *, generated_file_name: str | None = None) -> dict[str, Any] | None:
    """Count pytest results once from JUnit XML, including generated-suite outcomes."""
    if not report_path.is_file():
        return None
    try:
        root = ET.parse(report_path).getroot()
    except (ET.ParseError, OSError):
        return None
    metrics: dict[str, Any] = {"collected": 0, "passed": 0, "failed": 0, "errors": 0, "collection_errors": 0, "skipped": 0,
                               "generated_passed": 0, "generated_failed": 0, "generated_skipped": 0,
                               "generated_passed_tests": [], "generated_failed_tests": []}
    for case in root.iter("testcase"):
        generated = (
            (Path(case.attrib.get("file", "")).name == generated_file_name
             or case.attrib.get("classname", "").endswith(Path(generated_file_name).stem))
            if generated_file_name else
            "smarttest_generated" in (case.attrib.get("classname", "") + "/" + case.attrib.get("file", ""))
        )
        issue = next((child for child in case if child.tag in {"failure", "error", "skipped"}), None)
        case_detail = (case.attrib.get("name", "") + " " + (issue.attrib.get("message", "") if issue is not None else "") + " " + ((issue.text or "") if issue is not None else "")).lower()
        collection_error = issue is not None and issue.tag == "error" and (
            "collect" in case_detail or case.attrib.get("name", "").startswith(("tests.", "ERROR "))
        )
        if collection_error:
            metrics["errors"] += 1
            metrics["collection_errors"] += 1
            if generated:
                metrics["generated_failed"] += 1
                metrics["generated_failed_tests"].append(case.attrib.get("name", "collection_error"))
            continue
        metrics["collected"] += 1
        if issue is None:
            metrics["passed"] += 1
            if generated:
                metrics["generated_passed"] += 1
                metrics["generated_passed_tests"].append(case.attrib.get("name", "unknown").split("[", 1)[0])
        elif issue.tag == "failure":
            metrics["failed"] += 1
            if generated:
                metrics["generated_failed"] += 1
                metrics["generated_failed_tests"].append(case.attrib.get("name", "unknown").split("[", 1)[0])
        elif issue.tag == "error":
            metrics["errors"] += 1
            if generated:
                metrics["generated_failed"] += 1
                metrics["generated_failed_tests"].append(case.attrib.get("name", "unknown").split("[", 1)[0])
        elif issue.tag == "skipped":
            metrics["skipped"] += 1
            if generated:
                metrics["generated_skipped"] += 1
    metrics["generated_passed_tests"] = sorted(set(metrics["generated_passed_tests"]))
    metrics["generated_failed_tests"] = sorted(set(metrics["generated_failed_tests"]))
    return metrics


def summarize_failure_details(output: str, *, limit: int = 1200) -> str:
    """Reduce pytest tracebacks to each failed test's name and actionable cause."""
    headers = list(re.finditer(r"(?m)^_{3,}\s*(.*?)\s*_{3,}\s*$", output))
    summaries = []
    for index, header in enumerate(headers):
        name = header.group(1).strip()
        if "test_" not in name:
            continue
        end = headers[index + 1].start() if index + 1 < len(headers) else len(output)
        section = output[header.end():end]
        lines = section.splitlines()
        causes = [
            line.strip()[2:].strip()
            for line in lines
            if line.lstrip().startswith("E ")
            and re.search(r"(?:AssertionError|IntegrityError|NameError|TypeError|ValueError|KeyError|IndexError|ImportError|ModuleNotFoundError|TimeoutError)", line)
        ]
        cause = causes[-1] if causes else "pytest reported a failure; inspect the detailed log"
        assertion = next(
            (line.strip()[1:].strip() for line in lines if re.match(r"^>\s+.*\bassert\b", line)),
            None,
        )
        detail = f"{name}: {cause}"
        if assertion and "AssertionError" in cause:
            detail += f"; {assertion}"
        summaries.append(detail)
    rendered = "\n".join(f"- {item}" for item in summaries[:8])
    return rendered[:limit] if rendered else output.strip()[-limit:]
