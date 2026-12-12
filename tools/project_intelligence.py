"""Deterministic, bounded project model shared by SmartTest-AI agents.

This module records source facts separately from behavioral hypotheses. It does
not execute project code and deliberately avoids guessing runtime contracts.
"""

from __future__ import annotations

import ast
import configparser
import fnmatch
import hashlib
import json
import os
import re
import tomllib
import sys
from pathlib import Path
from typing import Any


_BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp)
_IGNORED_PROJECT_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "dist", "build",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".tox", ".cache", "site-packages",
}

_SAFE_CONTEXT_CONFIGS = {
    "pyproject.toml", "pytest.ini", "setup.cfg", "setup.py", "tox.ini", "Makefile",
    "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
    "Procfile", ".python-version", "runtime.txt", ".coveragerc", "environment.yml", "environment.yaml",
}
_SECRET_LINE = re.compile(r"(?im)^(\s*(?:[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API[_-]?KEY|PRIVATE[_-]?KEY|CREDENTIAL)[A-Z0-9_]*\s*[:=]\s*).+)$")
_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ENV_ASSIGNMENT = re.compile(r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[^\r\n]*")


def _redact_context(text: str) -> str:
    """Remove likely credential assignments before any project text is shared."""
    return _SECRET_LINE.sub(lambda match: match.group(1).split("=", 1)[0].split(":", 1)[0] + "=<redacted>", text)


def _environment_names(source: str) -> set[str]:
    return set().union(
        *[
            set(re.findall(pattern, source))
            for pattern in (
                r"\b(?:os\.)?getenv\s*\(\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]",
                r"\b(?:os\.)?environ(?:\.get)?\s*\(\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]",
                r"\b(?:os\.)?environ\s*\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]",
            )
        ]
    )


def _required_environ_accesses(tree: ast.Module) -> list[tuple[str, int]]:
    os_module_aliases = {"os"}
    environ_aliases = {"environ"}
    for node in tree.body:
        if isinstance(node, ast.Import):
            os_module_aliases.update(alias.asname or alias.name.split(".")[0] for alias in node.names if alias.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            environ_aliases.update(alias.asname or alias.name for alias in node.names if alias.name == "environ")
    result = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant) or not isinstance(node.slice.value, str):
            continue
        target = node.value
        direct = isinstance(target, ast.Attribute) and target.attr == "environ" and isinstance(target.value, ast.Name) and target.value.id in os_module_aliases
        direct = direct or isinstance(target, ast.Name) and target.id in environ_aliases
        if direct:
            result.append((node.slice.value, node.lineno))
    return result


def _pydantic_settings_fields(tree: ast.Module, relative: str) -> list[dict[str, Any]]:
    """Extract BaseSettings requirements without importing or executing project code."""
    settings_bases = {"BaseSettings"}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "pydantic_settings":
            settings_bases.update(alias.asname or alias.name for alias in node.names if alias.name == "BaseSettings")
    fields: list[dict[str, Any]] = []
    for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)
                and any((isinstance(base, ast.Name) and base.id in settings_bases)
                        or (isinstance(base, ast.Attribute) and base.attr in settings_bases) for base in node.bases)):
        prefix = ""
        for statement in cls.body:
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
                continue
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            value = statement.value
            if any(isinstance(target, ast.Name) and target.id == "model_config" for target in targets) and isinstance(value, ast.Call):
                for keyword in value.keywords:
                    if keyword.arg == "env_prefix" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
                        prefix = keyword.value.value
            if not isinstance(statement, ast.AnnAssign) or not isinstance(statement.target, ast.Name):
                continue
            name = statement.target.id
            annotation = ast.unparse(statement.annotation)
            default = statement.value
            alias = None
            alias_expression = None
            constraints: dict[str, Any] = {}
            if isinstance(default, ast.Call):
                for keyword in default.keywords:
                    if keyword.arg in {"alias", "validation_alias"}:
                        if isinstance(keyword.value, ast.Constant):
                            alias = keyword.value.value
                        else:
                            alias_expression = ast.unparse(keyword.value)
                    elif keyword.arg in {"gt", "ge", "lt", "le", "min_length", "max_length"} and isinstance(keyword.value, ast.Constant):
                        constraints[keyword.arg] = keyword.value.value
                if default.args and isinstance(default.args[0], ast.Constant) and default.args[0].value is Ellipsis:
                    required = True
                else:
                    required = not any(keyword.arg in {"default", "default_factory"} for keyword in default.keywords) and not bool(default.args)
            else:
                required = default is None
            env_name = str(alias) if alias else f"{prefix}{name}".upper()
            sensitive_default = bool(re.search(r"(?:SECRET|TOKEN|PASSWORD|PASSWD|API.?KEY|CREDENTIAL|DATABASE.?URL|DB.?URL)", env_name, re.I))
            safe_default = None
            if default is not None and not required and not sensitive_default:
                try:
                    value_node = default
                    if isinstance(default, ast.Call):
                        value_node = (default.args[0] if default.args else
                                      next((keyword.value for keyword in default.keywords if keyword.arg == "default"), None))
                    if value_node is not None:
                        literal = ast.literal_eval(value_node)
                        if isinstance(literal, (str, int, float, bool, type(None), list, tuple, dict)):
                            safe_default = literal
                except (ValueError, TypeError, SyntaxError):
                    pass
            fields.append({"class": cls.name, "field": name, "environment_name": env_name,
                           "annotation": annotation, "required": required,
                           "has_default": default is not None and not required,
                           "default_value": safe_default, "default_redacted": bool(default is not None and sensitive_default),
                           "alias_expression": alias_expression,
                           "constraints": constraints, "source": relative,
                           "line": getattr(statement, "lineno", 0),
                           "evidence": "pydantic_settings_base_settings_ast"})
    return fields


def _sqlalchemy_model_fields(tree: ast.Module, relative: str) -> list[dict[str, Any]]:
    """Extract conservative, source-backed mapped-column constraints without importing the project."""
    records: list[dict[str, Any]] = []

    def call_name(node: ast.AST) -> str:
        if isinstance(node, ast.Call):
            function = node.func
            return function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else ""
        return ""

    def literal_bool(node: ast.AST | None) -> bool | None:
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, bool) else None

    for cls in (item for item in ast.walk(tree) if isinstance(item, ast.ClassDef)):
        fields = []
        for statement in cls.body:
            target = statement.target if isinstance(statement, ast.AnnAssign) else None
            value = statement.value if isinstance(statement, (ast.Assign, ast.AnnAssign)) else None
            names = ([target.id] if isinstance(target, ast.Name) else [])
            if isinstance(statement, ast.Assign):
                names = [item.id for item in statement.targets if isinstance(item, ast.Name)]
            if not names or not isinstance(value, ast.Call) or call_name(value) not in {"Column", "mapped_column"}:
                continue
            keywords = {item.arg: item.value for item in value.keywords if item.arg}
            nullable = literal_bool(keywords.get("nullable"))
            primary_key = literal_bool(keywords.get("primary_key")) is True
            autoincrement = literal_bool(keywords.get("autoincrement"))
            has_default = any(
                key in keywords and not (isinstance(keywords[key], ast.Constant) and keywords[key].value is None)
                for key in ("default", "server_default")
            )
            annotation = ast.unparse(statement.annotation) if isinstance(statement, ast.AnnAssign) and statement.annotation else None
            non_optional_annotation = bool(annotation and not any(part in annotation for part in ("Optional[", "| None", "None |")))
            required = not primary_key and not has_default and autoincrement is not True and (nullable is False or (nullable is None and non_optional_annotation))
            fields.append({"name": names[0], "annotation": annotation, "nullable": nullable,
                           "primary_key": primary_key, "has_default": has_default,
                           "required_for_persistence": required, "evidence": "mapped_column_ast"})
        if fields:
            records.append({"class": cls.name, "file": relative, "fields": fields,
                            "evidence": "sqlalchemy_mapped_model_ast"})
    return records


def _bounded_file_text(root: Path, relative: str, limit: int) -> str:
    try:
        path = (root / relative).resolve()
        path.relative_to(root.resolve())
        if not path.is_file():
            return ""
        return _redact_context(path.read_text(encoding="utf-8", errors="replace"))[:limit]
    except (OSError, ValueError):
        return ""


def _project_context(root: Path, project_info: dict[str, Any], source_env_names: set[str] | None = None) -> dict[str, Any]:
    """Read bounded documentation/configuration as evidence; never execute commands."""
    docs: list[dict[str, str]] = []
    used = 0
    for relative in project_info.get("documentation_files", [])[:40]:
        remaining = 5_000 - used
        if remaining <= 0:
            break
        text = _bounded_file_text(root, str(relative), min(1_400, remaining))
        if not text.strip():
            continue
        docs.append({"path": str(relative), "excerpt": text, "evidence": "read_only_document_excerpt"})
        used += len(text)

    config: list[dict[str, str]] = []
    used = 0
    for relative in project_info.get("config_files", [])[:100]:
        path = Path(str(relative))
        if path.name not in _SAFE_CONTEXT_CONFIGS and not path.name.startswith(("Dockerfile", "docker-compose")) and not (
            ".github" in path.parts and "workflows" in path.parts and path.suffix.lower() in {".yml", ".yaml"}
        ):
            continue
        if path.name.endswith(".lock") or path.name in {"Pipfile.lock", "poetry.lock", "uv.lock", "pdm.lock", "pixi.lock"}:
            continue  # Lockfiles can be huge; dependency resolution reads their supported metadata separately.
        remaining = 4_000 - used
        if remaining <= 0:
            break
        text = _bounded_file_text(root, str(relative), min(1_500, remaining))
        if not text.strip():
            continue
        config.append({"path": str(relative), "excerpt": text, "evidence": "read_only_configuration_excerpt"})
        used += len(text)

    # Read templates only for variable names. Never read .env or secret files.
    env_names: set[str] = set(source_env_names or set())
    for path in (root / ".env.example", root / ".env.template", root / "env.example", root / "example.env"):
        if path.is_file():
            try:
                env_names.update(_ENV_ASSIGNMENT.findall(path.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    for item in [*docs, *config]:
        env_names.update(_ENV_REFERENCE.findall(item["excerpt"]))
    return {
        "documentation": docs,
        "configuration": config,
        "environment_variable_names": sorted(env_names)[:100],
        "documented_commands": [
            {"path": item["path"], "command": command, "executed": False}
            for item in [*docs, *config]
            for line in item["excerpt"].splitlines()
            for command in [re.sub(r"^\s*(?:[-*]\s*)?run\s*:\s*", "", line.strip(), flags=re.I)]
            if re.match(r"^\s*(?:[$>]\s*)?(?:python\s+-m\s+(?:pytest|unittest)|pytest\b|uv\s+(?:sync|run)|poetry\s+(?:install|run)|pip\s+install|make\s+(?:test|check)|docker\s+compose|docker-compose)\b", command, re.I)
        ][:30],
        "evidence_policy": "Read-only bounded excerpts; documented commands are hints only and are never executed.",
    }


def _dependency_declarations(root: Path, config_files: list[str]) -> dict[str, Any]:
    """Summarize common declarations by runtime/test intent without executing setup scripts."""
    runtime: list[str] = []
    testing: list[str] = []
    optional: list[str] = []
    python_constraints: list[dict[str, str]] = []
    lockfiles = [name for name in config_files if Path(name).name in {"poetry.lock", "uv.lock", "pdm.lock", "Pipfile.lock", "pixi.lock"}]
    for relative in config_files:
        path = root / relative
        name = path.name.lower()
        if name.startswith("requirements") and path.suffix == ".txt":
            try:
                lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                         if line.strip() and not line.lstrip().startswith(("#", "-"))]
            except OSError:
                lines = []
            (testing if re.search(r"(?:dev|test|testing)", name) else runtime).extend(lines)
        elif name == "pyproject.toml":
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            project = data.get("project", {})
            runtime.extend(str(item) for item in project.get("dependencies", []))
            if project.get("requires-python"):
                python_constraints.append({"source": relative, "constraint": str(project["requires-python"])})
            for group_name, values in project.get("optional-dependencies", {}).items():
                destination = testing if re.search(r"(?:dev|test|testing)", group_name, re.I) else optional
                destination.extend(str(item) for item in values)
            poetry = data.get("tool", {}).get("poetry", {})
            for dep_name, value in poetry.get("dependencies", {}).items():
                if dep_name.lower() == "python":
                    python_constraints.append({"source": relative, "constraint": str(value.get("version", "") if isinstance(value, dict) else value)})
                else:
                    runtime.append(f"{dep_name}{value.get('version', '') if isinstance(value, dict) else value}")
            for group_name, group in poetry.get("group", {}).items():
                destination = testing if re.search(r"(?:dev|test|testing)", group_name, re.I) else optional
                for dep_name, value in group.get("dependencies", {}).items():
                    destination.append(f"{dep_name}{value.get('version', '') if isinstance(value, dict) else value}")
            for group_name, values in data.get("dependency-groups", {}).items():
                destination = testing if re.search(r"(?:dev|test|testing)", group_name, re.I) else optional
                if isinstance(values, list):
                    for item in values:
                        if isinstance(item, str):
                            destination.append(item)
                        elif isinstance(item, dict) and isinstance(item.get("include-group"), str):
                            included = data.get("dependency-groups", {}).get(item["include-group"], [])
                            destination.extend(value for value in included if isinstance(value, str))
        elif name == "setup.cfg":
            try:
                parser = configparser.ConfigParser()
                parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, configparser.Error):
                continue
            runtime.extend(value.strip() for value in parser.get("options", "install_requires", fallback="").splitlines() if value.strip())
            for extra, values in parser.items("options.extras_require") if parser.has_section("options.extras_require") else []:
                (testing if re.search(r"(?:dev|test|testing)", extra, re.I) else optional).extend(
                    value.strip() for value in values.splitlines() if value.strip()
                )
    return {
        "runtime_declarations": list(dict.fromkeys(runtime))[:500],
        "test_declarations": list(dict.fromkeys(testing))[:500],
        "optional_declarations": list(dict.fromkeys(optional))[:300],
        "python_constraints": python_constraints[:30],
        "lockfiles_present": lockfiles,
        "declaration_policy": "Dependency groups are inferred from manifest sections/names; ambiguous extras remain optional. Lockfiles are identified but not treated as pip requirements.",
    }


def resolve_test_environment(root: str | Path, intelligence: dict[str, Any], test_paths: list[Path],
                             approved_mappings: dict[str, str] | None = None) -> dict[str, Any]:
    """Resolve only required settings backed by safe, explicit test evidence.

    Returned values are synthetic or test-fixture values; production dotenv and
    Compose assignments are deliberately never consumed.
    """
    project_root = Path(root).resolve()
    settings_fields = intelligence.get("environment_requirements", {}).get("settings_fields", [])
    settings_names = {item.get("environment_name") for item in settings_fields}
    direct_required = [item for item in intelligence.get("environment_requirements", {}).get("direct_required_variables", [])
                       if item.get("environment_name") not in settings_names]
    requirements = [*settings_fields, *direct_required]
    values: dict[str, str] = {}
    approved_mappings = approved_mappings or {}
    decisions: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    fixture_literals: list[tuple[str, str, str]] = []
    config_paths = {Path(path).resolve() for path in test_paths}
    config_paths.update(path.resolve() for path in project_root.rglob("conftest.py")
                        if path.is_file() and not any(part in _IGNORED_PROJECT_DIRS for part in path.relative_to(project_root).parts))
    for path in sorted(config_paths):
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError):
            continue
        relative = path.relative_to(project_root).as_posix()
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        fixture_functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and any(_decorator_name(item) == "fixture" for item in node.decorator_list)]
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, ast.Constant) or not isinstance(node.value.value, str):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id.upper().startswith("TEST_"):
                    owner = parents.get(node)
                    in_fixture = False
                    while owner:
                        if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            in_fixture = (owner in fixture_functions and any(
                                isinstance(child, ast.Name) and child.id == target.id for child in ast.walk(owner)
                            ) and any(
                                isinstance(child, ast.Call) and (
                                    "engine" in (child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")).lower()
                                    or "database" in (child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")).lower()
                                ) for child in ast.walk(owner)
                            ))
                            break
                        owner = parents.get(owner)
                    if not in_fixture:
                        in_fixture = any(
                            any(isinstance(child, ast.Name) and child.id == target.id for child in ast.walk(fixture))
                            and any(isinstance(child, ast.Call) and (
                                "engine" in (child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")).lower()
                                or "database" in (child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")).lower()
                            ) for child in ast.walk(fixture))
                            for fixture in fixture_functions
                        )
                    if in_fixture:
                        fixture_literals.append((target.id, node.value.value, relative))

    for field in requirements:
        if not field.get("required"):
            continue
        env_name = str(field.get("environment_name", ""))
        if field.get("alias_expression"):
            blockers.append({"environment_name": env_name, "annotation": field.get("annotation"),
                             "source": field.get("source"), "line": field.get("line"),
                             "reason": "Dynamic Pydantic alias cannot be mapped to an environment name statically."})
            continue
        annotation = str(field.get("annotation", "")).lower()
        selected: tuple[str, str] | None = None
        if env_name.upper().endswith(("DATABASE_URL", "DB_URL")) and "str" in annotation:
            candidates = [(name, value) for name, value, _source in fixture_literals
                          if ("DATABASE_URL" in name.upper() or "DB_URL" in name.upper())
                          and value.lower().startswith(("sqlite:", "sqlite+"))]
            if len({value for _name, value in candidates}) == 1:
                selected = (candidates[0][1], "explicit_sqlite_test_fixture")
            elif env_name in approved_mappings:
                approved_name = approved_mappings[env_name]
                approved = [(name, value) for name, value in candidates if name == approved_name]
                if len({value for _name, value in approved}) == 1:
                    selected = (approved[0][1], "analyst_selected_verified_sqlite_test_fixture")
        if selected:
            values[env_name] = selected[0]
            decisions.append({"environment_name": env_name, "status": "resolved", "value_source": selected[1],
                              "source_files": sorted({source for name, value, source in fixture_literals
                                                      if "DATABASE_URL" in name.upper() and value == selected[0]}),
                              "value_redacted": True, "test_only": True})
            continue
        constraints = field.get("constraints", {}) or {}
        if (env_name.upper().endswith("SECRET_KEY") and annotation in {"str", "string"}
                and set(constraints).issubset({"min_length", "max_length"})):
            # Intentionally conspicuous, non-secret sentinel. It is isolated to
            # the offline test container and cannot authenticate to a service.
            sentinel = "smarttest-test-only-secret-key-not-for-production"
            min_length = max(0, int(constraints.get("min_length", 0)))
            max_length = int(constraints.get("max_length", 256))
            if min_length > 256 or max_length < min_length or max_length < 1:
                blockers.append({"environment_name": env_name, "annotation": field.get("annotation"),
                                 "source": field.get("source"), "line": field.get("line"),
                                 "reason": "Secret setting constraints cannot be satisfied with a safe test-only sentinel."})
                continue
            sentinel = (sentinel + "x" * max(0, min_length - len(sentinel)))[:max_length]
            values[env_name] = sentinel
            decisions.append({"environment_name": env_name, "status": "resolved", "value_source": "synthetic_test_only_sentinel",
                              "source_files": [field.get("source")], "value_redacted": True, "test_only": True})
            continue
        blockers.append({"environment_name": env_name, "annotation": field.get("annotation"),
                         "source": field.get("source"), "line": field.get("line"),
                         "reason": "Required setting has no safe, source-backed test value."})
    configuration_candidates = sorted({(name, source) for name, value, source in fixture_literals
                                       if ("DATABASE_URL" in name.upper() or "DB_URL" in name.upper())
                                       and value.lower().startswith(("sqlite:", "sqlite+"))})
    return {"values": values, "decisions": decisions, "blockers": blockers,
            "configuration_candidates": [{"test_setting": name, "source": source, "scheme": value.split(":", 1)[0], "test_only": True}
                                          for name, source in configuration_candidates
                                          for value in [next(item[1] for item in fixture_literals if item[0] == name and item[2] == source)]],
            "status": "blocked" if blockers else "ready",
            "policy": "No .env, example env, Compose credentials, production URL, or documentation command is executed or copied."}


def resolve_runner_environment(root: str | Path, evidence_dir: str | Path | None = None) -> dict[str, Any]:
    """Reconstruct ephemeral test settings for any runner invocation.

    Only the names of approved Analyst mappings are read from run artifacts;
    values are re-derived from source-backed test fixtures and synthetic test
    sentinels. They are returned to the caller for immediate Docker staging and
    are never written to LangGraph checkpoints or run reports.
    """
    from adapters import detect_project, get_adapter

    project_root = Path(root).expanduser().resolve()
    info = detect_project(project_root)
    adapter = get_adapter(info.adapter)
    if adapter is None or not info.supported:
        return {"values": {}, "decisions": [], "blockers": [], "status": "unavailable",
                "policy": "No supported Python adapter is registered."}
    test_paths = adapter.discover_tests(project_root)
    intelligence = build_project_intelligence(project_root, info.to_dict(), test_paths)
    approved_mappings: dict[str, str] = {}
    if evidence_dir is not None:
        cursor = Path(evidence_dir).expanduser().resolve()
        for folder in (cursor, *cursor.parents):
            artifact = folder / "environment_preparation.json"
            if not artifact.is_file():
                continue
            try:
                payload = json.loads(artifact.read_text(encoding="utf-8"))
                candidate = payload.get("analyst_interpretation", {}).get("approved_mappings", {})
                if isinstance(candidate, dict):
                    approved_mappings = {str(key): str(value) for key, value in candidate.items()
                                         if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key))
                                         and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(value))}
            except (OSError, json.JSONDecodeError, AttributeError):
                pass
            break
    return resolve_test_environment(project_root, intelligence, test_paths, approved_mappings)


def _pytest_function_patterns(root: Path) -> list[str]:
    patterns = ["test_*"]
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            value = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace")).get("tool", {}).get("pytest", {}).get("ini_options", {}).get("python_functions")
            if isinstance(value, str) and value.strip():
                patterns = value.split()
            elif isinstance(value, list) and value:
                patterns = [str(item) for item in value]
        except (OSError, tomllib.TOMLDecodeError):
            pass
    for name in ("pytest.ini", "tox.ini", "setup.cfg"):
        path = root / name
        if not path.is_file():
            continue
        parser = configparser.ConfigParser()
        try:
            parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
            for section in ("pytest", "tool:pytest"):
                value = parser.get(section, "python_functions", fallback="")
                if value.strip():
                    patterns = value.split()
                    break
        except (OSError, configparser.Error):
            pass
    return patterns


def _test_support_modules(root: Path, collected_paths: list[Path]) -> list[dict[str, Any]]:
    """Index non-collected test helpers (fake/stub/mock modules) separately."""
    collected = {path.resolve() for path in collected_paths}
    support: list[dict[str, Any]] = []
    used = 0
    for current, directories, filenames in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in _IGNORED_PROJECT_DIRS)
        relative_dir = Path(current).relative_to(root)
        if not any(part in {"tests", "test"} for part in relative_dir.parts):
            continue
        for filename in sorted(filenames):
            path = Path(current) / filename
            if path.suffix != ".py" or path.resolve() in collected or path.name == "conftest.py":
                continue
            if used >= 2_500 or len(support) >= 12:
                break
            try:
                source = path.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(source, filename=str(path))
            except (OSError, SyntaxError):
                continue
            declarations = [node.name for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
            imports = []
            for node in tree.body:
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imports.append("." * (node.level or 0) + (node.module or ""))
            excerpt = _redact_context(source)[:min(450, 2_500 - used)]
            support.append({"file": path.relative_to(root).as_posix(), "declarations": declarations[:30],
                            "imports": imports[:30], "excerpt": excerpt, "evidence": "parsed_test_support_module"})
            used += len(excerpt)
        if used >= 2_500 or len(support) >= 12:
            break
    return support


def _decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any] | None:
    decorator = next((item for item in node.decorator_list if _decorator_name(item) == "fixture"), None)
    if decorator is None:
        return None
    scope = "function"
    if isinstance(decorator, ast.Call):
        for keyword in decorator.keywords:
            if keyword.arg == "scope" and isinstance(keyword.value, ast.Constant):
                scope = str(keyword.value.value)
    dependencies = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                    if arg.arg not in {"self", "cls", "request"}]
    called_names = {
        call.func.id if isinstance(call.func, ast.Name) else call.func.attr
        for call in ast.walk(node) if isinstance(call, ast.Call)
        and isinstance(call.func, (ast.Name, ast.Attribute))
    }
    annotation_text = " ".join(
        ast.unparse(argument.annotation) for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        if argument.annotation is not None
    ) + (f" {ast.unparse(node.returns)}" if node.returns is not None else "")
    resource_kinds = []
    if (called_names & {"create_engine", "create_async_engine", "sessionmaker", "async_sessionmaker"}
            or re.search(r"\b(?:AsyncSession|Session|Engine|Connection)\b", annotation_text)):
        resource_kinds.append("database")
    if (called_names & {"AsyncClient", "TestClient", "Client", "ASGITransport", "WSGITransport"}
            or re.search(r"\b(?:AsyncClient|TestClient|ASGITransport|WSGITransport)\b", annotation_text)):
        resource_kinds.append("http_client")
    return {"name": node.name, "path": "", "line": node.lineno, "scope": scope,
            "dependencies": dependencies, "async": isinstance(node, ast.AsyncFunctionDef),
            "resource_kinds": resource_kinds,
            "autouse": any(keyword.arg == "autouse" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
                            for decorator in node.decorator_list if isinstance(decorator, ast.Call)
                            for keyword in decorator.keywords),
            "evidence": f"@pytest.fixture {node.name} at line {node.lineno}"}


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = ", ".join(arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs))
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{node.name}({args}){returns}"


def _branch_record(node: ast.AST, relative: str, source: str, scope: ast.AST | None = None) -> dict[str, Any] | None:
    if not isinstance(node, _BRANCH_NODES):
        return None
    condition = getattr(node, "test", None)
    if condition is None:
        return None
    label = "if-expression" if isinstance(node, ast.IfExp) else "loop" if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) else "if"
    record = {
        "file": relative,
        "line": getattr(node, "lineno", 0),
        "end_line": getattr(node, "end_lineno", getattr(node, "lineno", 0)),
        "kind": label,
        "condition": ast.unparse(condition),
        "evidence": f"{relative}:{getattr(node, 'lineno', 0)} {ast.unparse(condition)}",
        "source_excerpt": "\n".join(source.splitlines()[max(0, getattr(node, "lineno", 1) - 1):getattr(node, "end_lineno", getattr(node, "lineno", 1))])[:500],
    }
    samples = _condition_samples(condition, scope)
    record["sample_evidence"] = "stdlib_regex_static_candidate_evaluation" if samples and isinstance(condition, ast.Call) else "operator_satisfying_candidate_untyped" if (
        isinstance(condition, ast.Compare) and isinstance(condition.left, ast.Name)
        and len(condition.comparators) == 1 and isinstance(condition.comparators[0], ast.Name)
    ) else "literal_comparison_sample" if isinstance(condition, ast.Compare) else "no_sample_proven"
    if isinstance(node, ast.If):
        record["then_outcome"] = _branch_outcome(node.body)
        record["else_outcome"] = _branch_outcome(node.orelse)
        record["condition_samples"] = samples
        record["then_lines"] = sorted({line for statement in node.body for child in ast.walk(statement)
                                       for line in range(getattr(child, "lineno", 0), getattr(child, "end_lineno", getattr(child, "lineno", 0)) + 1) if line})
        record["else_lines"] = sorted({line for statement in node.orelse for child in ast.walk(statement)
                                       for line in range(getattr(child, "lineno", 0), getattr(child, "end_lineno", getattr(child, "lineno", 0)) + 1) if line})
        for side in ("true", "false"):
            sample = record["condition_samples"].get(side)
            outcome_key = "then_outcome" if side == "true" else "else_outcome"
            outcome = record[outcome_key]
            if sample and outcome.get("kind") == "return":
                expression_node = ast.parse(outcome.get("expression", "None"), mode="eval").body
                value = _static_value(expression_node, sample)
                if value is not None:
                    outcome["value_for_sample"] = value
    return record


def _branch_outcome(statements: list[ast.stmt]) -> dict[str, Any]:
    for statement in statements:
        nodes = [statement, *ast.walk(statement)]
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and node is not statement:
                continue
            if isinstance(node, ast.Return):
                expression = ast.unparse(node.value) if node.value else "None"
                return {"kind": "return", "expression": expression,
                        "value": _static_value(node.value, {}) if node.value else None,
                        "evidence": f"return {expression}"}
            if isinstance(node, ast.Raise):
                expression = ast.unparse(node.exc) if node.exc else "bare raise"
                return {"kind": "raise", "expression": expression, "value": None,
                        "evidence": f"raise {expression}"}
    return {"kind": "unknown", "expression": "", "value": None, "evidence": "No direct return/raise was proven in this branch."}


def _static_value(node: ast.AST | None, bindings: dict[str, Any]) -> Any:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool, type(None))):
        return node.value
    if isinstance(node, ast.Name):
        return bindings.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _static_value(node.operand, bindings)
        if isinstance(value, (int, float)):
            return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left, right = _static_value(node.left, bindings), _static_value(node.right, bindings)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            try:
                if isinstance(node.op, ast.Add): return left + right
                if isinstance(node.op, ast.Sub): return left - right
                if isinstance(node.op, ast.Mult): return left * right
                if isinstance(node.op, ast.Div) and right: return left / right
                if isinstance(node.op, ast.FloorDiv) and right: return left // right
                if isinstance(node.op, ast.Mod) and right: return left % right
            except ArithmeticError:
                return None
    return None


def _condition_samples(condition: ast.AST, scope: ast.AST | None = None) -> dict[str, Any]:
    # For standard-library regex predicates with a literal local pattern,
    # evaluate a bounded, fixed candidate set without executing project code.
    if isinstance(condition, ast.Call) and len(condition.args) >= 2:
        method = condition.func.attr if isinstance(condition.func, ast.Attribute) else ""
        owner = condition.func.value.id if isinstance(condition.func, ast.Attribute) and isinstance(condition.func.value, ast.Name) else ""
        if owner == "re" and method in {"search", "match", "fullmatch"}:
            pattern_node, input_node = condition.args[:2]
            pattern = pattern_node.value if isinstance(pattern_node, ast.Constant) and isinstance(pattern_node.value, str) else None
            if pattern is None and isinstance(pattern_node, ast.Name) and scope is not None:
                matches = []
                direct_statements = set(scope.body)
                for statement in ast.walk(scope):
                    if getattr(statement, "lineno", 0) >= getattr(condition, "lineno", 0):
                        continue
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
                    if not any(isinstance(target, ast.Name) and target.id == pattern_node.id for target in targets):
                        continue
                    # Only linear, unconditional literal bindings are facts;
                    # a nested or dynamic rebinding makes the sample uncertain.
                    if statement not in direct_statements or not isinstance(statement.value, ast.Constant) or not isinstance(statement.value.value, str):
                        return {}
                    matches.append(statement)
                if matches:
                    pattern = max(matches, key=lambda item: item.lineno).value.value
            if pattern and isinstance(input_node, ast.Name):
                try:
                    import re
                    compiled = re.compile(pattern)
                    predicate = getattr(compiled, method)
                    pool = ("a", "a_a", "aa_bb", "A_A", "a_b_c", "", "0_0", "a-")
                    matching = next((value for value in pool if predicate(value)), None)
                    nonmatching = next((value for value in pool if not predicate(value)), None)
                    if matching is not None and nonmatching is not None:
                        return {"true": {input_node.id: matching}, "false": {input_node.id: nonmatching}}
                except (re.error, TypeError):
                    pass
    if not isinstance(condition, ast.Compare) or len(condition.ops) != 1 or len(condition.comparators) != 1:
        return {}
    left, right, op = condition.left, condition.comparators[0], condition.ops[0]
    if isinstance(left, ast.Name) and isinstance(right, ast.Name):
        if isinstance(op, ast.Lt): return {"true": {left.id: 0, right.id: 1}, "false": {left.id: 1, right.id: 0}}
        if isinstance(op, ast.LtE): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 1, right.id: 0}}
        if isinstance(op, ast.Gt): return {"true": {left.id: 1, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.GtE): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.Eq): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.NotEq): return {"true": {left.id: 0, right.id: 1}, "false": {left.id: 0, right.id: 0}}
        return {}
    if isinstance(left, ast.Name) and isinstance(right, ast.Constant):
        name, value, reversed_order = left.id, right.value, False
    elif isinstance(right, ast.Name) and isinstance(left, ast.Constant):
        name, value, reversed_order = right.id, left.value, True
    else:
        return {}
    if not isinstance(value, (int, float, str, bool, type(None))):
        return {}
    if reversed_order:
        op = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}.get(type(op), type(op))()
    if isinstance(op, ast.Lt) and isinstance(value, (int, float)):
        return {"true": {name: value - 1}, "false": {name: value}}
    if isinstance(op, ast.LtE) and isinstance(value, (int, float)):
        return {"true": {name: value}, "false": {name: value + 1}}
    if isinstance(op, ast.Gt) and isinstance(value, (int, float)):
        return {"true": {name: value + 1}, "false": {name: value}}
    if isinstance(op, ast.GtE) and isinstance(value, (int, float)):
        return {"true": {name: value}, "false": {name: value - 1}}
    if isinstance(op, ast.Eq):
        alternate = (value + 1) if isinstance(value, (int, float)) and not isinstance(value, bool) else (not value) if isinstance(value, bool) else object()
        if type(alternate) is not object:
            return {"true": {name: value}, "false": {name: alternate}}
    if isinstance(op, ast.NotEq):
        alternate = (value + 1) if isinstance(value, (int, float)) and not isinstance(value, bool) else (not value) if isinstance(value, bool) else object()
        if type(alternate) is not object:
            return {"true": {name: alternate}, "false": {name: value}}
    return {}


def build_project_intelligence(
    root: str | Path,
    project_info: dict[str, Any],
    test_paths: list[Path],
    uncovered: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an AST-backed inventory and fixture visibility map for this runner."""
    project_root = Path(root).resolve()
    source_files = list(project_info.get("source_files", []))[:500]
    uncovered_by_file = {str(item.get("file", "")): item for item in (uncovered or [])}
    modules: list[dict[str, Any]] = []
    branches: list[dict[str, Any]] = []
    imports: list[dict[str, Any]] = []
    parse_errors: list[dict[str, str]] = []
    source_env_names: set[str] = set()
    settings_fields: list[dict[str, Any]] = []
    data_models: list[dict[str, Any]] = []
    environment_sources: list[dict[str, Any]] = []
    direct_required_variables: dict[str, dict[str, Any]] = {}

    for relative in source_files:
        path = project_root / relative
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=relative)
        except (OSError, SyntaxError) as error:
            parse_errors.append({"file": relative, "error": f"{type(error).__name__}: {error}"[:300]})
            continue
        source_env_names.update(_environment_names(source))
        settings_fields.extend(_pydantic_settings_fields(tree, relative))
        data_models.extend(_sqlalchemy_model_fields(tree, relative))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                method = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if method in {"getenv", "get", "__getitem__"} and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", node.args[0].value):
                    environment_sources.append({"environment_name": node.args[0].value, "source": relative,
                                                "line": node.lineno, "usage": "environment_lookup", "evidence": "python_ast"})
        for name, line in _required_environ_accesses(tree):
            direct_required_variables.setdefault(name, {"environment_name": name, "annotation": "str", "required": True,
                                                         "source": relative, "line": line,
                                                         "evidence": "direct_os_environ_subscript"})
            environment_sources.append({"environment_name": name, "source": relative, "line": line,
                                        "usage": "required_environment_lookup", "evidence": "python_ast"})
        declarations = []
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

        def enclosing_functions(node):
            scopes = []
            parent = parents.get(node)
            while parent:
                if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    scopes.append(parent)
                parent = parents.get(parent)
            return scopes

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_scopes = enclosing_functions(node)
                class_owner = parents.get(node)
                while class_owner and not isinstance(class_owner, ast.ClassDef):
                    class_owner = parents.get(class_owner)
                qualified_parts = [scope.name for scope in reversed(nested_scopes)]
                if class_owner:
                    qualified_parts.insert(0, class_owner.name)
                qualified_parts.append(node.name)
                declarations.append({
                    "kind": "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                    "name": node.name, "qualified_name": ".".join(qualified_parts),
                    "callable_visibility": "nested_helper" if nested_scopes else "public_callable",
                    "enclosing_public_callable": nested_scopes[-1].name if nested_scopes else None,
                    "line": node.lineno, "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": _function_signature(node), "decorators": [_decorator_name(d) for d in node.decorator_list],
                    "docstring": (ast.get_docstring(node) or "")[:300],
                })
            elif isinstance(node, ast.ClassDef):
                declarations.append({"kind": "class", "name": node.name, "line": node.lineno,
                                     "end_line": getattr(node, "end_lineno", node.lineno),
                                     "bases": [ast.unparse(base) for base in node.bases],
                                     "docstring": (ast.get_docstring(node) or "")[:300]})
            enclosing_scope = parents.get(node)
            while enclosing_scope and not isinstance(enclosing_scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing_scope = parents.get(enclosing_scope)
            branch = _branch_record(node, relative, source, enclosing_scope)
            if branch:
                owner = parents.get(node)
                if isinstance(node, ast.If) and not node.orelse and owner:
                    siblings = getattr(owner, "body", [])
                    try:
                        next_statement = siblings[siblings.index(node) + 1]
                    except (ValueError, IndexError):
                        next_statement = None
                    if isinstance(next_statement, (ast.Return, ast.Raise)):
                        branch["end_line"] = max(int(branch.get("end_line", 0)), int(getattr(next_statement, "end_lineno", next_statement.lineno)))
                        branch["else_lines"] = sorted(set(branch.get("else_lines", [])) | set(range(next_statement.lineno, getattr(next_statement, "end_lineno", next_statement.lineno) + 1)))
                        branch["else_outcome"] = _branch_outcome([next_statement])
                        sample = branch.get("condition_samples", {}).get("false")
                        if sample and branch["else_outcome"].get("kind") == "return":
                            expression_node = ast.parse(branch["else_outcome"].get("expression", "None"), mode="eval").body
                            value = _static_value(expression_node, sample)
                            if value is not None:
                                branch["else_outcome"]["value_for_sample"] = value
                while owner and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    owner = parents.get(owner)
                if owner:
                    branch_callable = owner.name
                    scopes = enclosing_functions(owner)
                    public_owner = scopes[-1] if scopes else owner
                    function_name = public_owner.name
                    class_owner = parents.get(public_owner)
                    while class_owner and not isinstance(class_owner, ast.ClassDef):
                        class_owner = parents.get(class_owner)
                    if class_owner:
                        function_name = f"{class_owner.name}.{function_name}"
                    branch["target"] = f"{relative}::{function_name}"
                    branch["branch_callable"] = branch_callable
                    branch["nested_helper"] = bool(scopes)
                    branch["function_signature"] = _function_signature(public_owner)
                else:
                    branch["target"] = relative
                coverage = uncovered_by_file.get(relative, {})
                missing_lines = set(coverage.get("missing_lines", []))
                branch["uncovered_lines"] = sorted(line for line in missing_lines
                    if branch["line"] <= line <= branch["end_line"])
                branch["uncovered_true_lines"] = sorted(missing_lines.intersection(branch.get("then_lines", [])))
                branch["uncovered_false_lines"] = sorted(missing_lines.intersection(branch.get("else_lines", [])))
                branch["coverage_evidence"] = "uncovered" if branch["uncovered_lines"] else "not_identified_as_uncovered"
                branches.append(branch)
        imported: list[dict[str, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend({"module": alias.name, "kind": "import"} for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append({"module": "." * (node.level or 0) + (node.module or ""), "kind": "from_import"})
        imports.extend({"file": relative, **item} for item in imported[:100])
        modules.append({"file": relative, "sha256": hashlib.sha256(source.encode()).hexdigest(),
                        "declarations": declarations[:300], "imports": imported[:100],
                        "evidence": "parsed_source_ast"})

    # Pytest places generated tests under tests/smarttest_generated. Only
    # conftest files on that path's ancestor chain provide globally available
    # project fixtures to the generated module. Test-module fixtures are local.
    generated_test_dir = project_root / "tests" / "smarttest_generated"
    fixture_files = list(project_root.rglob("conftest.py"))
    fixture_files = [path for path in fixture_files if not any(part in _IGNORED_PROJECT_DIRS for part in path.relative_to(project_root).parts)]
    accessible_fixtures: list[dict[str, Any]] = []
    fixture_inventory: list[dict[str, Any]] = []
    for path in sorted({p.resolve() for p in fixture_files if p.is_file()}):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError) as error:
            parse_errors.append({"file": str(path.relative_to(project_root)), "error": f"{type(error).__name__}: {error}"[:300]})
            continue
        relative = path.relative_to(project_root).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            item = _fixture(node)
            if not item:
                continue
            item["path"] = relative
            item["visibility"] = (
                "accessible_to_generated_suite" if relative in {"conftest.py", "tests/conftest.py"}
                else "scoped_to_nested_test_directory"
            )
            fixture_inventory.append(item)
            if item["visibility"] == "accessible_to_generated_suite":
                accessible_fixtures.append(item)

    local_fixture_paths = {Path(item).resolve() for item in test_paths if Path(item).name != "conftest.py"}
    local_fixtures: list[dict[str, Any]] = []
    for path in sorted(local_fixture_paths):
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                item = _fixture(node)
                if item:
                    item["path"] = path.relative_to(project_root).as_posix()
                    item["visibility"] = "module_local_not_reusable_by_generated_suite"
                    local_fixtures.append(item)
                    fixture_inventory.append(item)

    tests: list[dict[str, Any]] = []
    test_function_patterns = _pytest_function_patterns(project_root)
    test_imports: list[dict[str, str]] = []
    source_declared_pytest_plugins: set[str] = set()
    for path in test_paths[:500]:
        try:
            test_source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(test_source, filename=str(path))
        except (OSError, SyntaxError):
            continue
        source_env_names.update(_environment_names(test_source))
        for name, line in _required_environ_accesses(tree):
            relative = path.relative_to(project_root).as_posix()
            direct_required_variables.setdefault(name, {"environment_name": name, "annotation": "str", "required": True,
                                                         "source": relative, "line": line,
                                                         "evidence": "direct_os_environ_subscript"})
            environment_sources.append({"environment_name": name, "source": relative, "line": line,
                                        "usage": "required_environment_lookup", "evidence": "python_ast"})
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                test_imports.extend({"file": path.relative_to(project_root).as_posix(), "module": alias.name, "kind": "import"} for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                test_imports.append({"file": path.relative_to(project_root).as_posix(), "module": "." * (node.level or 0) + (node.module or ""), "kind": "from_import"})
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if any(isinstance(target, ast.Name) and target.id == "pytest_plugins" for target in targets) and isinstance(value, (ast.List, ast.Tuple)):
                    source_declared_pytest_plugins.update(item.value for item in value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(fnmatch.fnmatch(node.name, pattern) for pattern in test_function_patterns):
                tests.append({"name": node.name, "file": path.relative_to(project_root).as_posix(),
                              "line": node.lineno, "fixtures": [arg.arg for arg in node.args.args],
                              "evidence": "parsed_existing_pytest_ast"})

    known_test_paths = {Path(path).resolve() for path in test_paths[:500]}
    known_test_paths.update(path.resolve() for path in project_root.rglob("conftest.py")
                            if path.is_file() and not any(part in _IGNORED_PROJECT_DIRS for part in path.relative_to(project_root).parts))
    for path in sorted(known_test_paths):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        relative = path.relative_to(project_root).as_posix()
        for name, line in _required_environ_accesses(tree):
            direct_required_variables.setdefault(name, {"environment_name": name, "annotation": "str", "required": True,
                                                         "source": relative, "line": line,
                                                         "evidence": "direct_os_environ_subscript"})
            environment_sources.append({"environment_name": name, "source": relative, "line": line,
                                        "usage": "required_environment_lookup", "evidence": "python_ast"})

    uncovered_records = []
    for item in (uncovered or [])[:100]:
        uncovered_records.append({"file": item.get("file"), "missing_lines": item.get("missing_lines", [])[:100],
                                  "missing_branches": item.get("missing_branches", [])[:100],
                                  "evidence": "coverage_json"})
    project_context = _project_context(project_root, project_info, source_env_names)
    for relative in (".env.example", ".env.template", "env.example", "example.env"):
        template = project_root / relative
        if template.is_file():
            try:
                for line_number, line in enumerate(template.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                    if match:
                        environment_sources.append({"environment_name": match.group(1), "source": relative,
                                                    "line": line_number, "usage": "example_template_name_only", "evidence": "dotenv_template_key"})
            except OSError:
                pass
    known_env_names = set(project_context.get("environment_variable_names", [])) | {item["environment_name"] for item in settings_fields}
    environment_sources.extend({"environment_name": item["environment_name"], "source": item["source"],
                                "line": item.get("line"), "usage": "pydantic_settings_field",
                                "required": item.get("required"), "annotation": item.get("annotation"),
                                "evidence": item.get("evidence")}
                               for item in settings_fields)
    for section in (project_context.get("documentation", []), project_context.get("configuration", [])):
        for item in section:
            for name in known_env_names:
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", item.get("excerpt", "")):
                    environment_sources.append({"environment_name": name, "source": item["path"],
                                                "usage": "documentation_or_configuration_reference", "evidence": item.get("evidence")})
    support_modules = _test_support_modules(project_root, test_paths)
    pytest_configuration = []
    pytest_plugins: set[str] = set(source_declared_pytest_plugins)
    for item in project_context["configuration"]:
        if Path(item["path"]).name not in {"pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"}:
            continue
        relevant_lines = [line.strip() for line in item["excerpt"].splitlines()
                          if re.search(r"pytest|asyncio|plugin|addopts|testpaths|python_files|markers", line, re.I)]
        if relevant_lines:
            pytest_configuration.append({"path": item["path"], "settings": relevant_lines[:80]})
        for match in re.finditer(r"pytest_plugins\s*=\s*\[([^\]]*)\]", item["excerpt"], re.S):
            pytest_plugins.update(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    local_module_names = {Path(item["file"]).stem for item in modules}
    for item in modules:
        parts = Path(item["file"]).parts
        if parts:
            local_module_names.add(parts[1] if parts[0] == "src" and len(parts) > 1 else parts[0])
    internal_edges = []
    for item in modules:
        for imported_item in item.get("imports", []):
            module_name = imported_item.get("module", "").lstrip(".")
            if module_name and module_name.split(".")[0] in local_module_names:
                internal_edges.append({"from": item["file"], "to": module_name, "evidence": "parsed_internal_import"})
    dependency_declarations = _dependency_declarations(project_root, project_info.get("config_files", []))
    return {
        "schema_version": 1,
        "project": project_info.get("name", project_root.name),
        "runner": {"adapter": project_info.get("adapter", "python"), "test_runner": "pytest",
                   "generated_test_path": "tests/smarttest_generated", "evidence": "PythonAdapter and generic_runner"},
        "architecture": {"source_files": len(modules), "modules": modules[:300], "entry_points": project_info.get("entry_points", []),
                         "frameworks_detected": project_info.get("frameworks", []), "internal_import_edges": internal_edges[:1000],
                         "evidence": "project inventory and parsed source AST"},
        "branches": branches[:1000],
        "imports": imports[:2000],
        "dependencies": {"manifests": [name for name in project_info.get("config_files", [])
                                          if Path(name).name.startswith("requirements") or Path(name).name in {"pyproject.toml", "setup.cfg", "Pipfile", "poetry.lock", "uv.lock", "pdm.lock"}],
                          **dependency_declarations,
                          "runtime_import_roots": sorted({item["module"].lstrip(".").split(".")[0] for item in imports if item["module"]}),
                          "test_import_roots": sorted({item["module"].lstrip(".").split(".")[0] for item in test_imports if item["module"]}),
                          "stdlib_modules": sorted({item["module"].split(".")[0] for item in imports
                              if item["module"].split(".")[0] in getattr(sys, "stdlib_module_names", set())}),
                          "third_party_import_roots": sorted({item["module"].lstrip(".").split(".")[0] for item in imports
                              if item["module"] and item["module"].lstrip(".").split(".")[0] not in getattr(sys, "stdlib_module_names", set())})},
        "configurations": project_info.get("config_files", []),
        "tests": tests[:2000], "test_imports": test_imports[:2000], "test_support_modules": support_modules,
        "test_environment": {"pytest_configuration": pytest_configuration, "declared_pytest_plugins": sorted(pytest_plugins),
                             "async_support_indicators": [value for value in sorted({item["module"].split(".")[0] for item in test_imports})
                                                          if "async" in value.lower() or value in {"anyio", "trio"}]},
        "fixtures": {"accessible_to_generated_suite": accessible_fixtures,
                     "module_local_not_reusable": local_fixtures, "inventory": fixture_inventory},
        "project_context": project_context,
        "environment_requirements": {"settings_fields": settings_fields[:300],
                                      "direct_required_variables": list(direct_required_variables.values())[:300],
                                      "variable_sources": environment_sources[:500],
                                      "policy": "Static Pydantic BaseSettings fields; values and project code are never executed during inspection."},
        "data_models": data_models[:200],
        "coverage_gaps": uncovered_records,
        "parse_errors": parse_errors,
        "uncertainties": ["Dynamic imports, runtime registration, plugin-provided fixtures and behavior not explicit in source are not proven by this static inventory.", "Inputs synthesized for comparisons between two untyped parameters are operator-satisfying candidates, not proof of runtime parameter types."],
    }


def enrich_project_intelligence(
    model: dict[str, Any], uncovered: list[dict[str, Any]], execution: dict[str, Any],
) -> dict[str, Any]:
    """Attach baseline/coverage evidence to a pre-environment static inventory."""
    by_file = {str(item.get("file", "")).replace("\\", "/"): item for item in uncovered}
    for branch in model.get("branches", []):
        coverage = by_file.get(str(branch.get("file", "")).replace("\\", "/"), {})
        missing_lines = set(coverage.get("missing_lines", []))
        branch["uncovered_lines"] = sorted(line for line in missing_lines
            if branch.get("line", 0) <= line <= branch.get("end_line", branch.get("line", 0)))
        branch["uncovered_true_lines"] = sorted(missing_lines.intersection(branch.get("then_lines", [])))
        branch["uncovered_false_lines"] = sorted(missing_lines.intersection(branch.get("else_lines", [])))
        branch["coverage_evidence"] = "uncovered" if branch["uncovered_lines"] else "baseline_did_not_identify_gap"
    model["coverage_gaps"] = [
        {"file": item.get("file"), "missing_lines": item.get("missing_lines", [])[:100],
         "missing_branches": item.get("missing_branches", [])[:100], "evidence": "coverage_json"}
        for item in uncovered[:100]
    ]
    coverage = execution.get("coverage") or {}
    model["baseline_evidence"] = {
        "execution_status": execution.get("execution_status", "unknown"),
        "collected": execution.get("collected"), "passed": execution.get("passed"),
        "failed": execution.get("failed"), "errors": execution.get("errors"),
        "pytest_config_source": execution.get("pytest_config_source"),
        "coverage_totals": coverage.get("totals", {}),
        "failure_summaries": [
            {"name": item.get("name"), "phase": item.get("phase"),
             "message": str(item.get("message") or item.get("detail") or "")[:500]}
            for item in execution.get("test_failures", [])[:12]
        ],
        "evidence": "pytest_and_coverage_baseline",
    }
    return model


def compact_project_intelligence(model: dict[str, Any], *, max_chars: int = 7_000) -> str:
    """Render a valid, bounded handoff prioritizing contracts and project conventions."""
    architecture = model.get("architecture", {})
    compact_modules = []
    for module in architecture.get("modules", [])[:120]:
        declarations = module.get("declarations", [])
        compact_modules.append({"file": module.get("file"), "symbols": [
            {key: declaration.get(key) for key in ("kind", "name", "qualified_name", "signature", "bases", "docstring") if declaration.get(key)}
            for declaration in declarations[:30]
        ]})
    project_context = model.get("project_context", {})
    compact = {
        "project": model.get("project"),
        "environment_requirements": model.get("environment_requirements", {}),
        "architecture": {"modules": compact_modules, "entry_points": architecture.get("entry_points", []),
                         "frameworks": architecture.get("frameworks_detected", []),
                         "internal_import_edges": architecture.get("internal_import_edges", [])[:80]},
        "branches": model.get("branches", [])[:40],
        "data_models": [{"class": item.get("class"), "file": item.get("file"),
                         "fields": item.get("fields", [])[:16], "evidence": item.get("evidence")}
                        for item in model.get("data_models", [])[:40]],
        "dependencies": {
            key: (value[:60] if isinstance(value, list) else value)
            for key, value in model.get("dependencies", {}).items()
        },
        "configurations": model.get("configurations", []),
        "project_context": {"documentation": project_context.get("documentation", [])[:8],
                            "configuration": project_context.get("configuration", [])[:8],
                            "environment_variable_names": project_context.get("environment_variable_names", []),
                            "documented_commands": project_context.get("documented_commands", [])[:20],
                            "evidence_policy": project_context.get("evidence_policy")},
        "test_environment": {
            "pytest_configuration": [
                {"path": item.get("path"), "settings": item.get("settings", [])[:16]}
                for item in model.get("test_environment", {}).get("pytest_configuration", [])[:8]
            ],
            "declared_pytest_plugins": model.get("test_environment", {}).get("declared_pytest_plugins", [])[:40],
            "async_support_indicators": model.get("test_environment", {}).get("async_support_indicators", [])[:30],
        },
        "tests": model.get("tests", [])[:60], "fixtures": model.get("fixtures", {}),
        "test_support_modules": model.get("test_support_modules", [])[:8],
        "coverage_gaps": model.get("coverage_gaps", [])[:40], "uncertainties": model.get("uncertainties", []),
    }
    rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    # Drop low-priority details by item, keeping valid JSON (never slice a JSON string).
    trim_steps = [
        lambda: compact["project_context"].update(documentation=compact["project_context"]["documentation"][:3], configuration=compact["project_context"]["configuration"][:4]),
        lambda: compact["architecture"].update(modules=compact["architecture"]["modules"][:40], internal_import_edges=compact["architecture"]["internal_import_edges"][:25]),
        lambda: compact.update(branches=compact["branches"][:15], tests=compact["tests"][:25], coverage_gaps=compact["coverage_gaps"][:15]),
        lambda: compact["fixtures"].update({key: value[:12] if isinstance(value, list) else value for key, value in compact["fixtures"].items()}),
        lambda: compact.update(data_models=[{**item, "fields": item.get("fields", [])[:8]} for item in compact["data_models"][:12]]),
    ]
    for trim in trim_steps:
        if len(rendered) <= max_chars:
            break
        trim()
        rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) > max_chars:
        compact["project_context"]["documentation"] = [
            {"path": item.get("path"), "excerpt": item.get("excerpt", "")[:350], "evidence": item.get("evidence")}
            for item in compact["project_context"]["documentation"][:2]
        ]
        compact["project_context"]["configuration"] = [
            {"path": item.get("path"), "excerpt": item.get("excerpt", "")[:250], "evidence": item.get("evidence")}
            for item in compact["project_context"]["configuration"][:2]
        ]
        for module in compact["architecture"]["modules"]:
            module["symbols"] = module["symbols"][:8]
        rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) > max_chars:
        compact = {
            "project": compact["project"],
            "architecture": {"modules": [
                {"file": module.get("file"), "symbols": module.get("symbols", [])[:4]}
                for module in compact["architecture"]["modules"][:15]
            ], "entry_points": compact["architecture"]["entry_points"][:15],
                "frameworks": compact["architecture"]["frameworks"][:20]},
            "dependencies": {key: value[:20] if isinstance(value, list) else value for key, value in compact["dependencies"].items()},
            "documentation": [{"path": item.get("path"), "excerpt": item.get("excerpt", "")[:160]}
                              for item in compact["project_context"]["documentation"][:2]],
            "test_environment": {"declared_pytest_plugins": compact["test_environment"]["declared_pytest_plugins"][:12],
                                 "async_support_indicators": compact["test_environment"]["async_support_indicators"][:12]},
            "data_models": [{"class": item.get("class"), "file": item.get("file"),
                             "fields": item.get("fields", [])[:6], "evidence": item.get("evidence")}
                            for item in compact.get("data_models", [])[:10]],
            "uncertainties": model.get("uncertainties", [])[:4],
        }
        rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    return rendered

