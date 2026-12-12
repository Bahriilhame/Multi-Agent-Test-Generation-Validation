from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
import os
from typing import Any

from fastapi import HTTPException
import httpx
from adapters import detect_project
from tools.agent_contracts import extract_test_types


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, project TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, run_dir TEXT, error TEXT);
                CREATE TABLE IF NOT EXISTS local_projects(path TEXT PRIMARY KEY, added_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS proposals(run_id TEXT NOT NULL, test_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,test_id));
                CREATE TABLE IF NOT EXISTS execution_results(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, created_at TEXT NOT NULL, proposal_ids TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL, manifest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, action TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS revalidation_jobs(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, test_id TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, payload TEXT NOT NULL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
            if "pid" not in columns:
                db.execute("ALTER TABLE runs ADD COLUMN pid INTEGER")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def audit(self, run_id: str | None, action: str, payload: Any):
        with self.connect() as db:
            db.execute("INSERT INTO audit(run_id,action,payload,created_at) VALUES(?,?,?,?)", (run_id, action, json.dumps(payload, ensure_ascii=False), now()))


def now() -> str:
    return datetime.now(UTC).isoformat()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_PROJECT_FINGERPRINT_IGNORED_DIRS = {
    ".git", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "node_modules", "site-packages", "build", "dist", ".tox",
}


def project_fingerprint(project: Path) -> str:
    """Match the CLI checkpoint fingerprint over detected source, tests and configs."""
    hasher = hashlib.sha256()
    inspected = detect_project(project).to_dict()
    paths = sorted(set(inspected.get("source_files", []) + inspected.get("test_files", []) + inspected.get("config_files", [])))
    for relative in paths:
        path = project / relative
        if path.is_file() and not path.is_symlink():
            hasher.update(relative.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(path.read_bytes())
            hasher.update(b"\0")
    return hasher.hexdigest()


def safe_path(root: Path, value: str, *, must_exist: bool = False) -> Path:
    root = root.resolve()
    candidate = (root / value).resolve(strict=must_exist)
    if candidate != root and root not in candidate.parents:
        raise HTTPException(400, "Path is outside the authorized workspace")
    current = root
    for part in Path(value).parts:
        if part in {"..", "~"}:
            raise HTTPException(400, "Path traversal is not allowed")
        current = current / part
        if current.is_symlink():
            resolved = current.resolve()
            if resolved != root and root not in resolved.parents:
                raise HTTPException(400, "Symlink escapes the authorized workspace")
    return candidate


def parse_tests(source: str, filename: str = "") -> list[dict[str, Any]]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise HTTPException(422, f"Invalid Python syntax at line {exc.lineno}: {exc.msg}") from exc
    tests: list[dict[str, Any]] = []
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    fixtures = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        (isinstance(dec, ast.Name) and dec.id == "fixture") or
        (isinstance(dec, ast.Attribute) and dec.attr == "fixture") or
        (isinstance(dec, ast.Call) and ((isinstance(dec.func, ast.Name) and dec.func.id == "fixture") or (isinstance(dec.func, ast.Attribute) and dec.func.attr == "fixture")))
        for dec in node.decorator_list
    )]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            tests.append(_test_record(node.name, node, source, filename))
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    tests.append(_test_record(f"{node.name}::{child.name}", child, source, filename))
    for record in tests:
        record["imports"] = [ast.unparse(node) for node in imports]
        record["fixtures"] = fixtures
    return tests


def _test_record(name: str, node: ast.AST, source: str, filename: str) -> dict[str, Any]:
    lines = source.splitlines()
    start = min([node.lineno, *[decorator.lineno for decorator in node.decorator_list]])
    end = getattr(node, "end_lineno", node.lineno)
    block = "\n".join(lines[start - 1:end])
    class_name = name.split("::", 1)[0] if "::" in name else None
    test_type = extract_test_types(textwrap.dedent(block)).get(node.name, "unclassified")
    return {"id": name, "name": name.split("::")[-1], "class_name": class_name, "filename": filename, "lineno": start, "end_lineno": end,
            "code": block, "fingerprint": digest(block.encode()), "test_type": test_type,
            "parametrized": any((isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "parametrize") for d in node.decorator_list)}


def test_index(project: Path) -> tuple[dict[str, dict[str, Any]], dict[str, bytes]]:
    found: dict[str, dict[str, Any]] = {}
    files: dict[str, bytes] = {}
    tests_root = project / "tests"
    if not tests_root.is_dir():
        return found, files
    for path in tests_root.rglob("test_*.py"):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(project).as_posix()
        content = path.read_bytes()
        files[rel] = content
        try:
            records = parse_tests(content.decode("utf-8"), rel)
        except (UnicodeDecodeError, HTTPException):
            continue
        for record in records:
            found.setdefault(record["id"], record)
    return found, files


class SmartTestService:
    def __init__(self, repo_root: Path, data_dir: Path):
        self.repo_root = repo_root.resolve()
        self.data_dir = data_dir.resolve()
        self.store = Store(self.data_dir / "desktop.sqlite3")
        self.llm_settings_path = self.data_dir / "llm-settings.json"
        self.processes: dict[str, subprocess.Popen] = {}
        self.run_cancellations: dict[str, threading.Event] = {}
        self.lock = threading.RLock()
        # Serialize LLM workloads and Docker-backed candidate validation in this desktop backend.
        # Competing CPU/GPU model requests can queue and make the workflow appear stalled.
        self.llm_workload_lock = threading.Lock()
        self.revalidation_cancellations: dict[str, threading.Event] = {}
        self.revalidation_semaphore = threading.Semaphore(1)
        self._recover_interrupted_runs()
        self._recover_interrupted_revalidations()
        self.allowed_roots = [self.repo_root, Path.home(), self.data_dir]

    def get_llm_settings(self) -> dict[str, Any]:
        defaults = {"provider": "ollama", "model": "qwen2.5-coder:7b", "base_url": "http://localhost:11434",
                    "temperature": 0.0, "top_p": None, "timeout_seconds": 180, "max_output_tokens": 512,
                    "rpm_limit": None, "tpm_limit": None}
        if self.llm_settings_path.is_file():
            try:
                saved = json.loads(self.llm_settings_path.read_text(encoding="utf-8"))
                defaults.update({key: saved[key] for key in defaults if key in saved})
            except (OSError, json.JSONDecodeError):
                pass
        defaults["credential_configured"] = self._credential_configured()
        return defaults

    @staticmethod
    def _credential_configured() -> bool:
        try:
            import keyring
            return bool(keyring.get_password("SmartTest-AI", "desktop-default"))
        except Exception:
            return bool(os.getenv("OPENAI_API_KEY"))

    def save_llm_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        allowed = {"provider", "model", "base_url", "temperature", "top_p", "timeout_seconds", "max_output_tokens", "rpm_limit", "tpm_limit"}
        if set(payload) - allowed:
            raise HTTPException(422, "Unsupported LLM settings field")
        current = self.get_llm_settings()
        config = {key: current[key] for key in allowed if key in current}
        config.update(payload)
        if config["provider"] not in {"ollama", "openai-compatible"}:
            raise HTTPException(422, "provider must be ollama or openai-compatible")
        if not isinstance(config["model"], str) or not config["model"].strip() or len(config["model"]) > 160:
            raise HTTPException(422, "model must be non-empty text (maximum 160 characters)")
        if not isinstance(config["base_url"], str) or not config["base_url"].startswith(("http://", "https://")) or len(config["base_url"]) > 1000:
            raise HTTPException(422, "base_url must be an HTTP(S) URL")
        parsed_base_url = urlsplit(config["base_url"])
        if parsed_base_url.username or parsed_base_url.password or parsed_base_url.query or parsed_base_url.fragment:
            raise HTTPException(422, "Do not embed credentials or query parameters in base_url")
        if not isinstance(config["temperature"], (int, float)) or not 0 <= config["temperature"] <= 2:
            raise HTTPException(422, "temperature must be between 0 and 2")
        if config["top_p"] is not None and (not isinstance(config["top_p"], (int, float)) or not 0 < config["top_p"] <= 1):
            raise HTTPException(422, "top_p must be greater than 0 and at most 1")
        if not isinstance(config["timeout_seconds"], int) or not 10 <= config["timeout_seconds"] <= 3600:
            raise HTTPException(422, "timeout_seconds must be from 10 to 3600")
        if not isinstance(config["max_output_tokens"], int) or not 32 <= config["max_output_tokens"] <= 8192:
            raise HTTPException(422, "max_output_tokens must be from 32 to 8192")
        for field, maximum in (("rpm_limit", 100_000), ("tpm_limit", 10_000_000)):
            if config[field] is not None and (not isinstance(config[field], int) or not 1 <= config[field] <= maximum):
                raise HTTPException(422, f"{field} must be null or from 1 to {maximum}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.llm_settings_path.write_text(json.dumps({key: config[key] for key in allowed}, indent=2), encoding="utf-8")
        return self.get_llm_settings()

    def save_llm_credential(self, secret: str) -> dict[str, bool]:
        if not secret or len(secret) > 4096:
            raise HTTPException(422, "API key must contain 1 to 4096 characters")
        try:
            import keyring
            backend = keyring.get_keyring()
            backend_module = type(backend).__module__.lower()
            if os.name == "nt" and "windows" not in backend_module:
                raise RuntimeError("Windows Credential Manager backend is not active")
            if not any(name in backend_module for name in ("windows", "macos", "secretservice", "kwallet")):
                raise RuntimeError("No trusted operating-system credential backend is active")
            keyring.set_password("SmartTest-AI", "desktop-default", secret)
        except Exception as error:
            raise HTTPException(503, "Secure OS credential storage is unavailable; no key was saved") from error
        return {"credential_configured": True}

    def delete_llm_credential(self) -> dict[str, bool]:
        try:
            import keyring
            keyring.delete_password("SmartTest-AI", "desktop-default")
        except Exception as error:
            if "PasswordDeleteError" not in type(error).__name__ and "NotFound" not in type(error).__name__:
                raise HTTPException(503, "Secure OS credential storage is unavailable") from error
        return {"credential_configured": False}

    def test_llm_connection(self) -> dict[str, Any]:
        config = self.get_llm_settings()
        base = config["base_url"].rstrip("/")
        if config["provider"] == "ollama":
            url = base + "/api/tags"
            headers = {}
        else:
            url = (base if base.endswith("/v1") else base + "/v1") + "/models"
            try:
                import keyring
                key = keyring.get_password("SmartTest-AI", "desktop-default") or os.getenv("OPENAI_API_KEY")
            except Exception:
                key = os.getenv("OPENAI_API_KEY")
            if not key:
                raise HTTPException(422, "Enregistrez d'abord une clé API dans le coffre sécurisé.")
            headers = {"Authorization": f"Bearer {key}"}
        try:
            response = httpx.get(url, headers=headers, timeout=8)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise HTTPException(502, f"LLM connection check failed: {type(error).__name__}") from error
        return {"connected": True, "provider": config["provider"], "model": config["model"], "checked_endpoint": url}

    def _recover_interrupted_revalidations(self):
        with self.store.connect() as db:
            jobs = db.execute("SELECT * FROM revalidation_jobs WHERE status IN ('queued','running')").fetchall()
            for row in jobs:
                payload = json.loads(row["payload"])
                can_review = bool((payload.get("deterministic") or {}).get("eligible"))
                status = "human_review_required" if can_review else "failed"
                phase = "human_review_required" if can_review else "interrupted"
                message = "Le backend a redémarré pendant la revue; les vérifications déterministes ont été conservées." if can_review else "Le backend a redémarré avant la fin des vérifications déterministes."
                payload.update({"phase": phase, "progress": 100, "llm_error": message, "logs": [*payload.get("logs", []), message]})
                db.execute("UPDATE revalidation_jobs SET status=?,updated_at=?,payload=? WHERE id=?", (status, now(), json.dumps(payload, ensure_ascii=False), row["id"]))
                db.execute("INSERT INTO audit(run_id,action,payload,created_at) VALUES(?,?,?,?)", (row["run_id"], "proposal_revalidation_llm_unavailable" if can_review else "proposal_revalidation_failed", json.dumps({"job_id": row["id"], "test_id": row["test_id"], **payload}, ensure_ascii=False), now()))

    @staticmethod
    def validate_compatible_project(path: Path) -> Path:
        if not path.is_dir():
            raise HTTPException(422, "Le dossier choisi n'existe pas ou n'est pas un dossier.")
        markers = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini", "requirements.txt", "Pipfile")
        has_python = any(path.rglob("*.py"))
        if not has_python and not any((path / marker).is_file() for marker in markers):
            raise HTTPException(422, "Projet incompatible : aucun fichier Python ni manifeste Python reconnu.")
        return path.resolve()

    def register_local_project(self, value: str) -> dict[str, str]:
        try:
            path = Path(value).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(400, "Le dossier du projet est introuvable ou inaccessible.") from exc
        path = self.validate_compatible_project(path)
        with self.store.connect() as db:
            db.execute("INSERT OR IGNORE INTO local_projects(path,added_at) VALUES(?,?)", (str(path), now()))
        return {"name": path.name, "path": str(path)}

    def authorize_project(self, value: str) -> Path:
        try:
            path = Path(value).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(400, "Le dossier du projet est introuvable ou inaccessible.") from exc
        with self.store.connect() as db:
            registered = db.execute("SELECT 1 FROM local_projects WHERE path=?", (str(path),)).fetchone() is not None
        if not path.is_dir() or not registered and not any(path == root or root in path.parents for root in self.allowed_roots):
            raise HTTPException(400, "Choose an existing project folder under your home directory or repository")
        return self.validate_compatible_project(path)

    def _has_live_project_run(self, project: Path) -> bool:
        """Use backend-owned live workers, not stale SQLite status rows, as the lock source."""
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id FROM runs WHERE project=? AND status IN ('pending','queued','running')",
                (str(project),),
            ).fetchall()
        active_ids = set(self.run_cancellations)
        for row in rows:
            run_id = row["id"]
            if run_id not in active_ids:
                continue
            process = self.processes.get(run_id)
            if process is None:
                return True  # queued worker, before its CLI process is registered
            try:
                if process.poll() is None:
                    return True
            except Exception:
                return True  # conservatively treat an uninspectable live handle as active
        return False

    def clone_github(self, url: str) -> dict[str, str]:
        match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", url.strip(), re.IGNORECASE)
        if not match or match.group(1) in {".", ".."} or match.group(2) in {".", ".."}:
            raise HTTPException(422, "URL invalide. Utilisez https://github.com/proprietaire/depot pour un dépôt public.")
        owner, repository = match.groups()
        target = self.data_dir / "projects" / owner / repository.removesuffix(".git")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if not (target / ".git").is_dir():
                raise HTTPException(409, "Le dossier de destination existe déjà et n'est pas un dépôt Git.")
            remote = subprocess.run(["git", "-C", str(target), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10)
            if remote.returncode or remote.stdout.strip().rstrip("/").removesuffix(".git").lower() != f"https://github.com/{owner}/{repository.removesuffix('.git')}".lower():
                raise HTTPException(409, "Un dépôt différent existe déjà à cet emplacement de clonage.")
        else:
            try:
                clone = subprocess.run(["git", "clone", "--depth", "1", "--", f"https://github.com/{owner}/{repository.removesuffix('.git')}.git", str(target)],
                                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
            except FileNotFoundError as exc:
                raise HTTPException(503, "Git n'est pas installé ou n'est pas accessible dans PATH.") from exc
            except subprocess.TimeoutExpired as exc:
                shutil.rmtree(target, ignore_errors=True)
                raise HTTPException(504, "Le clonage GitHub a dépassé 10 minutes.") from exc
            if clone.returncode:
                shutil.rmtree(target, ignore_errors=True)
                detail = (clone.stderr or clone.stdout).strip()[-1200:]
                raise HTTPException(404 if "repository not found" in detail.lower() else 502, f"Échec du clonage GitHub : {detail or 'git clone a échoué.'}")
        self.validate_compatible_project(target)
        return {"name": repository.removesuffix(".git"), "path": str(target.resolve()), "url": f"https://github.com/{owner}/{repository.removesuffix('.git')}"}

    def start_run(self, payload: dict[str, Any]) -> str:
        project = self.authorize_project(payload["project"])
        profiles = payload.get("agent_profiles") or {}
        allowed_roles = {"analyst", "analyst_repair", "generator", "generator_repair", "critic", "critic_json_repair"}
        allowed_fields = {"provider", "model", "base_url", "api_key_env", "api_key_ref", "temperature", "top_p", "reasoning_effort", "timeout_seconds", "num_ctx", "num_thread", "keep_alive", "max_output_tokens", "max_prompt_chars", "source_chars", "task_chars", "tests_chars", "execution_chars", "intelligence_chars", "history_chars", "prompt_suffix"}
        if not isinstance(profiles, dict) or set(profiles) - allowed_roles:
            raise HTTPException(422, "agent_profiles must be an object keyed by supported agent roles")
        for role, profile in profiles.items():
            if not isinstance(profile, dict) or set(profile) - allowed_fields:
                raise HTTPException(422, f"Invalid profile fields for agent {role}")
            for name, value in profile.items():
                if name == "provider" and value not in {"ollama", "openai-compatible"}:
                    raise HTTPException(422, f"{role}.provider must be ollama or openai-compatible")
                if name == "reasoning_effort" and value is not None and (not isinstance(value, str) or value not in {"low", "medium", "high"}):
                    raise HTTPException(422, f"{role}.reasoning_effort must be low, medium or high")
                if name == "base_url" and value is not None:
                    endpoint = urlsplit(value)
                    if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                        raise HTTPException(422, f"{role}.base_url must be HTTP(S) and cannot embed credentials")
                if name == "api_key_env" and value is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", value):
                    raise HTTPException(422, f"{role}.api_key_env must be an environment variable name")
                if name == "api_key_ref" and value is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value):
                    raise HTTPException(422, f"{role}.api_key_ref must be a credential alias")
                if name in {"model", "provider", "base_url", "api_key_env", "api_key_ref", "keep_alive", "prompt_suffix", "reasoning_effort"} and value is not None and not isinstance(value, str):
                    raise HTTPException(422, f"{role}.{name} must be text")
                if name in {"model", "provider", "base_url", "api_key_env", "api_key_ref", "keep_alive", "prompt_suffix", "reasoning_effort"}:
                    limit = 120 if name == "model" else 100 if name == "keep_alive" else 12_000
                    if value is not None and len(value) > limit:
                        raise HTTPException(422, f"{role}.{name} exceeds {limit} characters")
                elif name in {"temperature", "top_p"}:
                    valid = isinstance(value, (int, float)) and not isinstance(value, bool)
                    bounds = (0, 2) if name == "temperature" else (0, 1)
                    if not valid or not bounds[0] <= value <= bounds[1] or name == "top_p" and value == 0:
                        raise HTTPException(422, f"{role}.{name} is outside the supported range")
                else:
                    maximum = {"timeout_seconds": 3600, "num_ctx": 32768, "num_thread": 256,
                               "max_output_tokens": 4096, "max_prompt_chars": 50000,
                               "source_chars": 50000, "task_chars": 50000, "tests_chars": 50000,
                               "execution_chars": 50000, "intelligence_chars": 50000, "history_chars": 50000}[name]
                    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
                        raise HTTPException(422, f"{role}.{name} must be an integer from 1 to {maximum}")
        if len(json.dumps(profiles, ensure_ascii=False)) > 100_000:
            raise HTTPException(422, "agent_profiles exceeds the 100 KB limit")
        if not self.llm_workload_lock.acquire(blocking=False):
            raise HTTPException(409, "Une exécution LLM/Docker est déjà en cours. Attendez sa fin avant de lancer un autre workflow.")
        run_id = uuid.uuid4().hex[:16]
        settings = payload.get("llm_settings") or self.get_llm_settings()
        effective_profiles = self._effective_agent_profiles(settings, profiles)
        try:
            with self.lock:
                if self._has_live_project_run(project):
                    raise HTTPException(409, "Ce projet est déjà en cours d'exécution et ne peut pas être modifié.")
                with self.store.connect() as db:
                    source_fingerprint = project_fingerprint(project)
                    db.execute("INSERT INTO runs(id,project,status,created_at) VALUES(?,?,?,?)", (run_id, str(project), "queued", now()))
                self.run_cancellations[run_id] = threading.Event()
                self.store.audit(run_id, "run_started", {
                    "provider": settings.get("provider"), "model": payload.get("model") or settings.get("model"),
                    "requested_global_max_output_tokens": settings.get("max_output_tokens"),
                    "agent_profiles_requested": profiles, "agent_profiles_effective": effective_profiles,
                    "timeout_seconds": settings.get("timeout_seconds"), "project_fingerprint": source_fingerprint,
                    "started_at": now(),
                })
            thread = threading.Thread(target=self._run_pipeline, args=(run_id, project, payload), daemon=True)
            thread.start()
        except Exception:
            self.run_cancellations.pop(run_id, None)
            self.llm_workload_lock.release()
            raise
        return run_id

    @staticmethod
    def _effective_agent_profiles(settings: dict[str, Any], profiles: dict[str, Any]) -> dict[str, Any]:
        from tools.agent_runtime import agent_profile

        roles = ("analyst", "analyst_repair", "generator", "generator_repair", "critic", "critic_json_repair")
        defaults = {
            "provider": settings.get("provider", "ollama"),
            "model": settings.get("model", "qwen2.5-coder:7b"),
            "base_url": settings.get("base_url"),
            "temperature": settings.get("temperature", 0),
            "top_p": settings.get("top_p"),
            "timeout_seconds": settings.get("timeout_seconds", 180),
            "max_output_tokens": settings.get("max_output_tokens", 512),
        }
        result = {}
        for role in roles:
            merged = defaults | (profiles.get(role) or {})
            result[role] = agent_profile(role, {"agent_profiles": {role: merged}, "llm_timeout_seconds": merged["timeout_seconds"]})
        return result

    def _recover_interrupted_runs(self):
        """Reconcile persisted active rows with CLI processes across backend restarts."""
        with self.store.connect() as db:
            rows = db.execute("SELECT id,pid,status,run_dir FROM runs WHERE status IN ('pending','queued','running')").fetchall()
        for row in rows:
            pid = row["pid"]
            terminated = False
            persisted_report = self.read_json(Path(row["run_dir"]) / "report.json", {}) if row["run_dir"] else {}
            if isinstance(persisted_report, dict) and persisted_report:
                with self.store.connect() as db:
                    db.execute("UPDATE runs SET status='completed',error=NULL,pid=NULL WHERE id=? AND status IN ('pending','queued','running')", (row["id"],))
                self.store.audit(row["id"], "run_recovered_as_completed", {"report_status": persisted_report.get("status"), "functional_outcome": persisted_report.get("outcome")})
                continue
            pid = pid or self._find_cli_process_for_run(str(row["id"]))
            detail = "Backend redémarré avant la fin du workflow; le run est conservé comme interrompu et peut être repris explicitement depuis son checkpoint."
            if pid:
                command = self._process_command_line(int(pid))
                expected = str((self.repo_root / "platform_cli.py").resolve()).lower()
                if command and expected in command.lower() and re.search(r"(?:^|\s)run(?:\s|$)", command, re.IGNORECASE):
                    terminated = self._terminate_pid(int(pid))
                    detail += " Processus CLI orphelin arrêté." if terminated else " Le processus CLI orphelin n'a pas pu être arrêté automatiquement."
                elif command is None:
                    detail += " Aucun processus associé n'était actif."
                elif not command:
                    detail += " L'identité du processus n'a pas pu être vérifiée; aucun autre PID n'a été arrêté."
                else:
                    detail += " Le PID n'a pas été arrêté car son identité ne correspondait pas au CLI SmartTest-AI."
            with self.store.connect() as db:
                db.execute("UPDATE runs SET status='interrupted',error=?,pid=NULL WHERE id=? AND status IN ('pending','queued','running')", (detail, row["id"]))
            self.store.audit(row["id"], "run_recovered_as_interrupted", {"previous_status": row["status"], "pid": pid, "process_terminated": terminated, "detail": detail})

    def _process_command_line(self, pid: int) -> str | None:
        if os.name == "nt":
            script = f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}'; if($p){{[Console]::Write($p.CommandLine)}}"
            try:
                result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=5)
                if result.returncode:
                    return ""
                return result.stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                return ""
        try:
            return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except FileNotFoundError:
            return None
        except OSError:
            return ""

    def _find_cli_process_for_run(self, run_id: str) -> int | None:
        """Locate pre-migration CLI children whose SQLite row has no stored PID."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", run_id):
            return None
        expected = str((self.repo_root / "platform_cli.py").resolve()).lower()
        if os.name == "nt":
            expected_literal = expected.replace("'", "''")
            script = (
                "$id='" + run_id + "'; $p=Get-CimInstance Win32_Process | Where-Object "
                + r"{$_.Name -match '^(python|pythonw)(\.exe)?$' -and $_.CommandLine -and "
                + "$_.CommandLine.ToLower().Contains('" + expected_literal + "') -and $_.CommandLine.Contains('--run-id') -and $_.CommandLine.Contains($id)} "
                + "| Select-Object -First 1 -ExpandProperty ProcessId; if($p){[Console]::Write($p)}"
            )
            try:
                result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=8)
                value = result.stdout.strip()
                return int(value) if result.returncode == 0 and value.isdigit() else None
            except (OSError, subprocess.SubprocessError, ValueError):
                return None
        try:
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit() or int(entry.name) == os.getpid():
                    continue
                try:
                    command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").lower()
                except OSError:
                    continue
                if expected in command and run_id.lower() in command and "--run-id" in command and re.search(r"(?:^|\s)run(?:\s|$)", command):
                    return int(entry.name)
        except OSError:
            return None
        return None

    @staticmethod
    def _terminate_pid(pid: int) -> bool:
        try:
            if os.name == "nt":
                result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True, timeout=10)
                return result.returncode == 0
            os.killpg(pid, signal.SIGTERM)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    def _run_pipeline(self, run_id: str, project: Path, payload: dict[str, Any]):
        args = [sys.executable, str(self.repo_root / "platform_cli.py"), "run", str(project), "--iterations", str(max(1, min(5, int(payload.get("iterations", 2))))),
                "--repair-attempts", str(max(0, min(5, int(payload.get("repair_attempts", 2))))), "--timeout", str(max(1, int(payload.get("timeout", 180)))),
                "--llm-timeout", str(max(10, int(payload.get("llm_timeout", 600)))), "--workflow-timeout", str(max(60, int(payload.get("workflow_timeout", 7200)))), "--run-id", run_id]
        if payload.get("model"):
            args.extend(["--model", str(payload["model"])])
        llm_settings = payload.get("llm_settings") or self.get_llm_settings()
        child_env = os.environ.copy()
        child_env.update({
            "SMARTTEST_LLM_PROVIDER": str(llm_settings.get("provider", "ollama")),
            "SMARTTEST_LLM_BASE_URL": str(llm_settings.get("base_url", "http://localhost:11434")),
            "SMARTTEST_LLM_API_KEY_REF": "desktop-default",
            "SMARTTEST_LLM_TEMPERATURE": str(llm_settings.get("temperature", 0)),
            "SMARTTEST_LLM_TIMEOUT_SECONDS": str(llm_settings.get("timeout_seconds", 180)),
            "SMARTTEST_LLM_MAX_OUTPUT_TOKENS": str(llm_settings.get("max_output_tokens", 512)),
        })
        for setting, environment in (("rpm_limit", "SMARTTEST_LLM_RPM_LIMIT"), ("tpm_limit", "SMARTTEST_LLM_TPM_LIMIT")):
            if llm_settings.get(setting) is not None:
                child_env[environment] = str(llm_settings[setting])
        if llm_settings.get("top_p") is not None:
            child_env["SMARTTEST_LLM_TOP_P"] = str(llm_settings["top_p"])
        child_env["SMARTTEST_LLM_API_KEY_ENV"] = "SMARTTEST_DESKTOP_API_KEY"
        child_env["OLLAMA_MODEL"] = str(payload.get("model") or llm_settings.get("model", "qwen2.5-coder:7b"))
        profiles = payload.get("agent_profiles") or {}
        if profiles:
            profile_path = self.data_dir / "agent-configs" / f"{run_id}.json"
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            profile_path.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8")
            args.extend(["--agent-config", str(profile_path)])
            self.store.audit(run_id, "agent_profiles_configured", {"profiles": profiles, "config_path": str(profile_path)})
        if payload.get("mutation_testing"):
            args.extend(["--mutation-testing", "--max-mutants", str(max(1, min(100, int(payload.get("max_mutants", 20)))))])
        kwargs: dict[str, Any] = {"cwd": self.repo_root, "env": child_env, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
                                  "text": True, "encoding": "utf-8", "errors": "replace", "bufsize": 1}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", project.name).strip("._")[:60] or "project"
            run_dir = self.repo_root / "experiments" / "projects" / safe_name / run_id
            with self.lock:
                cancellation = self.run_cancellations.get(run_id)
                if cancellation and cancellation.is_set():
                    with self.store.connect() as db:
                        db.execute("UPDATE runs SET status='cancelled',error='Cancelled before CLI process creation.' WHERE id=?", (run_id,))
                    self.store.audit(run_id, "run_cancelled_before_start", {})
                    return
            proc = subprocess.Popen(args, **kwargs)
            terminate_after_register = False
            with self.lock:
                self.processes[run_id] = proc
                cancellation = self.run_cancellations.get(run_id)
                terminate_after_register = bool(cancellation and cancellation.is_set())
                if not terminate_after_register:
                    with self.store.connect() as db:
                        db.execute("UPDATE runs SET status=?,pid=?,run_dir=? WHERE id=?", ("running", proc.pid, str(run_dir), run_id))
            if terminate_after_register:
                self._terminate_pid(proc.pid)
            log_path = self.data_dir / "logs" / f"{run_id}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("w", encoding="utf-8") as log:
                if proc.stdout:
                    for line in proc.stdout:
                        log.write(line)
                        log.flush()
            code = proc.wait()
            with self.store.connect() as db:
                existing = db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
                cancelled = bool(existing and existing["status"] == "cancelled")
                report = self.read_json(run_dir / "report.json", {}) if run_dir.is_dir() else {}
                workflow_finished = isinstance(report, dict) and bool(report)
                status = "cancelled" if cancelled else "completed" if workflow_finished else "failed"
                error = None if status != "failed" else f"CLI exited with code {code} without a final workflow report"
                db.execute("UPDATE runs SET status=?,error=?,pid=NULL WHERE id=?", (status, error, run_id))
            if run_dir.is_dir() and status != "cancelled":
                self._load_proposals(run_id, project, run_dir)
            self.store.audit(run_id, "pipeline_finished", {"exit_code": code, "status": status,
                              "functional_outcome": report.get("outcome") if isinstance(report, dict) else None,
                              "report_status": report.get("status") if isinstance(report, dict) else None})
        except Exception as exc:
            with self.store.connect() as db:
                db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(exc), run_id))
            self.store.audit(run_id, "pipeline_error", {"error": str(exc)})
        finally:
            with self.lock:
                self.processes.pop(run_id, None)
                self.run_cancellations.pop(run_id, None)
            self.llm_workload_lock.release()

    def _load_proposals(self, run_id: str, project: Path, run_dir: Path):
        generated_dir = run_dir / "generated_tests"
        report = self.read_json(run_dir / "report.json", {})
        candidates = [generated_dir / name for name in (
            "test_generated_best.py", "test_generated_final.py",
            "test_generated_unvalidated.py", "test_generated.py",
        )]
        iteration_candidates = sorted(
            generated_dir.glob("test_generated_iteration-*.py"),
            key=lambda path: [int(value) if value.isdigit() else value for value in re.split(r"(\d+)", path.name)],
            reverse=True,
        )
        candidates.extend(iteration_candidates)
        report_candidate = report.get("final_test_suite") if isinstance(report, dict) else None
        if report_candidate:
            reported = Path(report_candidate)
            candidates.insert(0, reported if reported.is_absolute() else run_dir / reported)
        candidate = next((path for path in candidates if path.is_file()), None)
        if candidate is None:
            return
        proposed_source = candidate.read_text(encoding="utf-8")
        proposed = parse_tests(proposed_source, candidate.name)
        current, current_files = test_index(project)
        project_tests_dir = project / "tests"
        target_default = "tests/test_smarttest_generated.py"
        payloads = []
        for item in proposed:
            old = current.get(item["id"])
            status = "unchanged" if old and old["fingerprint"] == item["fingerprint"] else "modified" if old else "new"
            target = old["filename"] if old else target_default
            item.update({"status": status, "decision": "pending", "original_code": old["code"] if old else "",
                         "target": target, "source_fingerprint": old["fingerprint"] if old else None,
                         "target_file_fingerprint": digest(current_files[target]) if target in current_files else None,
                         "proposed_code": item["code"], "ai_generated_code": item["code"], "code_revision": 0,
                         "edit_history": [], "critic_validation": None, "origin": "SmartTest-AI agents"})
            payloads.append(item)
        report = self.read_json(run_dir / "report.json", {})
        # Omission from a generated candidate is not an instruction to delete a
        # workspace test. Only an explicit deletion manifest may create one.
        explicit_deletions = report.get("deleted_tests", []) if isinstance(report, dict) else []
        explicit_ids = {item if isinstance(item, str) else item.get("id") for item in explicit_deletions if isinstance(item, (str, dict))}
        for test_id, old in current.items():
            if test_id not in explicit_ids:
                continue
            old_item = dict(old)
            old_item.update({"status": "deleted", "decision": "pending", "original_code": old["code"], "target": old["filename"],
                             "source_fingerprint": old["fingerprint"], "target_file_fingerprint": digest(current_files[old["filename"]]),
                             "proposed_code": "", "origin": "SmartTest-AI agents"})
            payloads.append(old_item)
        with self.store.connect() as db:
            for item in payloads:
                db.execute("INSERT OR REPLACE INTO proposals(run_id,test_id,payload) VALUES(?,?,?)", (run_id, item["id"], json.dumps(item, ensure_ascii=False)))
        self.store.audit(run_id, "proposals_loaded", {"count": len(payloads), "candidate": str(candidate)})

    @staticmethod
    def read_json(path: Path, default: Any = None) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Run not found")
        result = dict(row)
        run_dir = Path(result["run_dir"]) if result.get("run_dir") else None
        result["report"] = self.read_json(run_dir / "report.json", {}) if run_dir else {}
        with self.store.connect() as db:
            result["audit"] = [{**dict(event), "payload": json.loads(event["payload"])} for event in
                               db.execute("SELECT id,action,payload,created_at FROM audit WHERE run_id=? ORDER BY id", (run_id,))]
        result["launch_configuration"] = {}
        for event in result["audit"]:
            if event.get("action") == "run_started":
                result["launch_configuration"] = event.get("payload", {})
                break
        usage_path = run_dir / "llm_calls.json" if run_dir else None
        result["live_llm_usage"] = self.read_json(usage_path, {"total": 0, "calls": []}) if usage_path else {"total": 0, "calls": []}
        result["events"] = self.read_jsonl(run_dir / "events.jsonl") if run_dir else []
        result["traces"] = self.read_jsonl(run_dir / "agent_traces.jsonl") if run_dir else []
        result["iteration_history"] = self.read_json(run_dir / "iteration_history.json", []) if run_dir else []
        result["ledger"] = self.read_json(run_dir / "problem_ledger.json", []) if run_dir else []
        result["critic_responses"] = [p.read_text(encoding="utf-8", errors="replace") for p in sorted(run_dir.glob("critic_response_iteration-*.txt"))] if run_dir else []
        result["proposals"] = self.proposals(run_id)
        # Older/blocked runs may have archived generated suites but no proposal
        # rows because the final best/final alias was never written. Recover
        # only when the database has no review state; never overwrite human
        # decisions or edits already persisted for this run.
        if not result["proposals"] and run_dir and run_dir.is_dir():
            project_path = Path(result["project"]).resolve()
            self._load_proposals(run_id, project_path, run_dir)
            result["proposals"] = self.proposals(run_id)
        report_execution = (result.get("report") or {}).get("execution") or {}
        for proposal in result["proposals"]:
            proposal["execution_evidence"] = self._proposal_execution_evidence(proposal, report_execution)
            versions = [{"revision": 0, "origin": "AI Generated", "code": proposal.get("ai_generated_code") or proposal.get("proposed_code", "")}]
            for entry in proposal.get("edit_history", []):
                if isinstance(entry, dict):
                    versions.append({"revision": entry.get("revision"), "origin": "Previous version", "code": entry.get("code", "")})
            if int(proposal.get("code_revision", 0)) > 0:
                versions.append({"revision": proposal.get("code_revision"), "origin": "Human Modified" if proposal.get("manual_edit") else "Current version", "code": proposal.get("proposed_code", "")})
            proposal["candidate_versions"] = versions
        result["candidate_validation"] = self._latest_candidate_validation(run_id, result["proposals"])
        launch = result.get("launch_configuration") or {}
        baseline_fingerprint = launch.get("project_fingerprint") or (result.get("report") or {}).get("project_fingerprint_sha256")
        project = Path(result["project"]).resolve()
        active_status = result.get("status") in {"pending", "queued", "running"}
        workspace_edit_recorded = any(event.get("action") == "workspace_file_saved" for event in result.get("audit", []))
        if baseline_fingerprint and not active_status and project.is_dir():
            result["current_project_fingerprint"] = project_fingerprint(project)
            result["source_stale"] = workspace_edit_recorded or result["current_project_fingerprint"] != baseline_fingerprint
        else:
            result["current_project_fingerprint"] = baseline_fingerprint
            result["source_stale"] = workspace_edit_recorded
        if result["source_stale"]:
            # Keep archived evidence intact, but never present it as current HITL proof.
            result["candidate_validation"] = None
            for proposal in result["proposals"]:
                proposal["workspace_validation_stale"] = True
        else:
            for proposal in result["proposals"]:
                proposal["workspace_validation_stale"] = False
        result["human_review_events"] = self._revalidation_events(result["audit"])
        result["logs"] = (self.data_dir / "logs" / f"{run_id}.log").read_text(encoding="utf-8", errors="replace")[-60000:] if (self.data_dir / "logs" / f"{run_id}.log").is_file() else ""
        return result

    @staticmethod
    def _proposal_execution_evidence(proposal: dict[str, Any], execution: dict[str, Any]) -> list[dict[str, Any]]:
        """Attach immutable report evidence to a proposal for historical review."""
        name = str(proposal.get("name", ""))
        evidence: list[dict[str, Any]] = []
        for case in execution.get("test_cases", []) or []:
            case_name = str(case.get("name", "")).split("[", 1)[0].split("::")[-1]
            if case_name == name and case.get("generated", True):
                evidence.append({key: case.get(key) for key in (
                    "name", "status", "phase", "failure_category", "test_type",
                    "duration_seconds", "message", "file", "generated",
                ) if case.get(key) is not None})
        for failure in execution.get("test_failures", []) or []:
            if str(failure.get("name", "")).split("[", 1)[0].split("::")[-1] == name:
                phase = failure.get("phase")
                phase_source = "archived_junit_classification"
                if failure.get("outcome") == "failure":
                    # Pytest/JUnit reports call-phase assertion/runtime failures
                    # as failures; preserve the archived field separately.
                    phase_source = "derived_from_junit_failure_outcome"
                    if phase == "collection":
                        phase = "call"
                record = {key: failure.get(key) for key in (
                    "name", "outcome", "category", "detail", "file", "generated",
                ) if failure.get(key) is not None}
                record["phase"] = phase
                record["phase_source"] = phase_source
                if not any(item.get("name") == record.get("name") and item.get("message") == record.get("detail") for item in evidence):
                    evidence.append(record)
        return evidence

    def save_workspace_file(self, project_value: str, relative: str, content: str,
                            expected_fingerprint: str | None) -> dict[str, Any]:
        """Save an explicit user edit inside the local workspace with optimistic concurrency."""
        project = self.authorize_project(project_value)
        relative = relative.replace("\\", "/")
        parts = Path(relative).parts
        # Candidate/run artifacts live under experiments and are never edited
        # through the project workspace endpoint. A project's own
        # tests/smarttest_generated directory, however, is ordinary user-owned
        # source after Apply and must remain editable like any other test.
        blocked = _PROJECT_FINGERPRINT_IGNORED_DIRS | {"experiments"}
        if not parts or any(part in {"", ".", ".."} or part.lower() in blocked for part in parts):
            raise HTTPException(400, "Ce chemin est protégé ou hors des fichiers du projet éditables.")
        file_path = safe_path(project, relative, must_exist=False)
        if not file_path.is_file() or file_path.is_symlink():
            raise HTTPException(404, "Le fichier doit exister et être un fichier normal du projet.")
        if file_path.stat().st_size > 2_000_000 or len(content.encode("utf-8")) > 2_000_000:
            raise HTTPException(413, "Les fichiers de plus de 2 MB ne sont pas éditables dans Monaco.")
        suffix = file_path.suffix.lower()
        editable_suffixes = {".py", ".pyi", ".toml", ".ini", ".cfg", ".conf", ".yaml", ".yml", ".json", ".md", ".rst", ".txt", ".lock", ".sh", ".bat", ".ps1", ".sql", ".xml", ".env", ".example", ".properties", ".js", ".jsx", ".ts", ".tsx", ".css", ".html"}
        editable_names = {"makefile", "dockerfile", "procfile", ".env", ".gitignore", ".dockerignore", ".python-version"}
        if suffix not in editable_suffixes and file_path.name.lower() not in editable_names and not file_path.name.lower().startswith(".env."):
            raise HTTPException(415, "Type de fichier non textuel ou non pris en charge par l'éditeur.")
        with self.lock:
            if self._has_live_project_run(project):
                raise HTTPException(409, "Modification bloquée pendant un workflow actif; annulez-le ou attendez sa fin.")
            current = file_path.read_bytes()
            current_fingerprint = digest(current)
            if expected_fingerprint != current_fingerprint:
                raise HTTPException(409, "Le fichier a changé depuis son ouverture. Rechargez-le avant d'enregistrer pour éviter d'écraser des modifications concurrentes.")
            updated = content.encode("utf-8")
            if updated == current:
                return {"path": relative, "fingerprint": current_fingerprint, "changed": False, "source_stale_runs": []}
            temp_path = file_path.with_name(file_path.name + ".smarttest-save-" + uuid.uuid4().hex)
            try:
                temp_path.write_bytes(updated)
                os.replace(temp_path, file_path)
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            new_fingerprint = digest(updated)
            stale_run_ids = []
            with self.store.connect() as db:
                rows = db.execute("SELECT id FROM runs WHERE project=?", (str(project),)).fetchall()
            for row in rows:
                stale_run_ids.append(row["id"])
                self.store.audit(row["id"], "workspace_file_saved", {
                    "path": relative, "previous_fingerprint": current_fingerprint,
                    "new_fingerprint": new_fingerprint, "invalidates": ["baseline", "candidate", "individual_validation", "checkpoint"],
                })
        return {"path": relative, "fingerprint": new_fingerprint, "changed": True, "source_stale_runs": stale_run_ids}

    @staticmethod
    def _require_current_workspace(run: dict[str, Any]) -> None:
        if run.get("source_stale"):
            raise HTTPException(409, "Le projet a changé depuis ce run; ses preuves et sa baseline sont historiques. Lancez un nouveau workflow avant d'accepter ou d'appliquer des tests.")

    @staticmethod
    def read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        items = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
                if isinstance(value, dict): items.append(value)
            except json.JSONDecodeError:
                continue
        return items

    def proposals(self, run_id: str) -> list[dict[str, Any]]:
        with self.store.connect() as db:
            rows = db.execute("SELECT payload FROM proposals WHERE run_id=?", (run_id,)).fetchall()
        proposals = [json.loads(row[0]) for row in rows]
        for proposal in proposals:
            proposal["current_fingerprint"] = digest(proposal.get("proposed_code", "").encode("utf-8"))
        return proposals

    def save_proposal_edit(self, run_id: str, test_id: str, code: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] not in {"completed", "failed"}: raise HTTPException(409, "Tests can be edited after the workflow stops.")
        records = parse_tests(code)
        with self.store.connect() as db:
            row = db.execute("SELECT payload FROM proposals WHERE run_id=? AND test_id=?", (run_id, test_id)).fetchone()
            if not row: raise HTTPException(404, "Test proposal not found")
            proposal = json.loads(row[0])
            if proposal["status"] in {"unchanged", "deleted", "applied"}: raise HTTPException(409, "This proposal cannot be edited after Apply; create a new review run for further changes.")
            if len(records) != 1 or records[0]["id"] != proposal["id"].split("::")[-1]:
                raise HTTPException(422, "Edit exactly one pytest test and preserve its name.")
            clean_code = records[0]["code"]
            old_code = proposal["proposed_code"]
            if clean_code != old_code:
                old_revision = int(proposal.get("code_revision", 0))
                proposal.setdefault("edit_history", []).append({"revision": old_revision, "code": old_code,
                    "fingerprint": digest(old_code.encode()), "saved_at": now(), "source": "previous_version"})
                proposal["code_revision"] = old_revision + 1
                proposal["proposed_code"] = clean_code
                proposal["imports"] = list(dict.fromkeys([*proposal.get("imports", []), *records[0].get("imports", [])]))
                proposal["manual_edit"] = clean_code != proposal.get("ai_generated_code", old_code)
                proposal["critic_validation"] = None
                proposal["decision"] = "pending"
                db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, test_id))
        if clean_code != old_code:
            self.store.audit(run_id, "proposal_edit_saved", {"test_id": test_id, "revision": proposal["code_revision"], "fingerprint": digest(clean_code.encode())})
        return proposal

    def reset_proposal_edit(self, run_id: str, test_id: str) -> dict[str, Any]:
        proposal = next((item for item in self.proposals(run_id) if item["id"] == test_id), None)
        if not proposal: raise HTTPException(404, "Test proposal not found")
        restored = self.save_proposal_edit(run_id, test_id, proposal.get("ai_generated_code", proposal["proposed_code"]))
        self.store.audit(run_id, "proposal_reset", {"test_id": test_id, "revision": restored.get("code_revision", 0)})
        return restored

    def revalidate_proposal(self, run_id: str, test_id: str, retry_unavailable: bool = False) -> dict[str, Any]:
        run = self.get_run(run_id)
        self._require_current_workspace(run)
        proposal = next((item for item in run["proposals"] if item["id"] == test_id), None)
        if not proposal: raise HTTPException(404, "Test proposal not found")
        if proposal.get("status") == "applied": raise HTTPException(409, "This test was already applied; start a new review run to change it.")
        code = proposal["proposed_code"]
        fingerprint = digest(code.encode())
        evidence = next((record["result"] for record in self.execution_results(run_id)
            if test_id in record["proposal_ids"]
            and record["result"].get("preview_code_fingerprints", {}).get(test_id) == fingerprint
            and record["result"].get("preview_code_revisions", {}).get(test_id, 0) == proposal.get("code_revision", 0)
            and any(case.get("generated") and case.get("name", "").split("[", 1)[0].split("::")[-1] == proposal["name"] and case.get("status") == "passed" for case in record["result"].get("test_cases", []))), None)
        if not evidence: raise HTTPException(409, "Run the latest saved test version successfully before revalidating its relevance.")
        existing = proposal.get("critic_validation") or {}
        if existing.get("fingerprint") == fingerprint and existing.get("revision") == proposal.get("code_revision", 0) and (existing.get("llm_status") == "completed" or existing.get("method") == "deterministic_block" or existing.get("method") == "human_review" and not retry_unavailable):
            return {"test_id": test_id, "status": "completed", "cached": True, "validation": existing}
        with self.store.connect() as db:
            statuses = "'queued','running'" if retry_unavailable else "'queued','running','human_review_required'"
            active = db.execute(f"SELECT * FROM revalidation_jobs WHERE run_id=? AND test_id=? AND status IN ({statuses}) ORDER BY created_at DESC LIMIT 1", (run_id, test_id)).fetchone()
            if active: return {"job_id": active["id"], "test_id": test_id, "status": active["status"], **json.loads(active["payload"])}
        if not self.llm_workload_lock.acquire(blocking=False):
            raise HTTPException(409, "Un workflow LLM/Docker est déjà en cours. Réessayez la revalidation après sa fin.")
        job_id = uuid.uuid4().hex
        payload = {"revision": proposal.get("code_revision", 0), "fingerprint": fingerprint, "progress": 0, "phase": "queued", "logs": ["Revalidation ciblée en attente."], "deterministic": None}
        try:
            with self.store.connect() as db:
                db.execute("INSERT INTO revalidation_jobs(id,run_id,test_id,status,created_at,updated_at,payload) VALUES(?,?,?,?,?,?,?)", (job_id, run_id, test_id, "queued", now(), now(), json.dumps(payload, ensure_ascii=False)))
            cancel = threading.Event()
            with self.lock: self.revalidation_cancellations[job_id] = cancel
            self.store.audit(run_id, "proposal_revalidation_started", {"job_id": job_id, "test_id": test_id, "revision": payload["revision"]})
            threading.Thread(target=self._run_revalidation, args=(job_id, run_id, test_id, cancel), daemon=True).start()
        except Exception:
            self.llm_workload_lock.release()
            raise
        return {"job_id": job_id, "test_id": test_id, "status": "queued", **payload}

    def _save_revalidation_job(self, job_id: str, status: str, payload: dict[str, Any], *, event: str | None = None):
        with self.store.connect() as db:
            row = db.execute("SELECT run_id,test_id,status FROM revalidation_jobs WHERE id=?", (job_id,)).fetchone()
            if not row: return
            if row["status"] == "cancelled" and status != "cancelled": return
            db.execute("UPDATE revalidation_jobs SET status=?,updated_at=?,payload=? WHERE id=?", (status, now(), json.dumps(payload, ensure_ascii=False), job_id))
        if event: self.store.audit(row["run_id"], event, {"job_id": job_id, "test_id": row["test_id"], **payload})

    def get_revalidation_job(self, run_id: str, job_id: str) -> dict[str, Any]:
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM revalidation_jobs WHERE id=? AND run_id=?", (job_id, run_id)).fetchone()
        if not row: raise HTTPException(404, "Revalidation job not found")
        return {"job_id": row["id"], "run_id": row["run_id"], "test_id": row["test_id"], "status": row["status"], "created_at": row["created_at"], "updated_at": row["updated_at"], **json.loads(row["payload"])}

    def cancel_revalidation(self, run_id: str, job_id: str) -> dict[str, Any]:
        job = self.get_revalidation_job(run_id, job_id)
        if job["status"] not in {"queued", "running"}: raise HTTPException(409, "Revalidation job is already finished")
        with self.lock:
            event = self.revalidation_cancellations.get(job_id)
            if event: event.set()
        job["status"] = "cancelled"
        job["phase"] = "cancelled"
        job["logs"] = [*job.get("logs", []), "Annulation demandée par l’utilisateur."]
        self._save_revalidation_job(job_id, "cancelled", {key: value for key, value in job.items() if key not in {"job_id", "run_id", "test_id", "created_at", "updated_at", "status"}}, event="proposal_revalidation_cancelled")
        return self.get_revalidation_job(run_id, job_id)

    def human_validate_proposal(self, run_id: str, job_id: str, note: str = "") -> dict[str, Any]:
        job = self.get_revalidation_job(run_id, job_id)
        if job["status"] != "human_review_required": raise HTTPException(409, "Human confirmation is available only when the semantic LLM review is unavailable.")
        if not (job.get("deterministic") or {}).get("eligible"): raise HTTPException(409, "Deterministic checks did not authorize human relevance confirmation.")
        run = self.get_run(run_id)
        proposal = next((item for item in run["proposals"] if item["id"] == job["test_id"]), None)
        if not proposal or proposal.get("code_revision", 0) != job.get("revision") or digest(proposal["proposed_code"].encode()) != job.get("fingerprint"):
            raise HTTPException(409, "The proposal changed; validate its latest revision instead.")
        evidence = self._passing_preview(run_id, proposal)
        if not evidence: raise HTTPException(409, "A passing Docker execution of the latest revision is still required.")
        validation = {"revision": job["revision"], "fingerprint": job["fingerprint"], "accepted": True, "method": "human_review",
            "llm_status": "unavailable", "deterministic": job.get("deterministic"), "summary": "Pertinence confirmée explicitement par un humain après vérification des preuves déterministes.", "human_note": note[:1000], "validated_at": now()}
        proposal["critic_validation"] = validation
        with self.store.connect() as db: db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, proposal["id"]))
        payload = {**job, "status": "completed_human", "phase": "human_confirmed", "progress": 100, "validation": validation, "logs": [*job.get("logs", []), "Pertinence confirmée par l’utilisateur; preuve Docker vérifiée."], "completed_at": now()}
        self._save_revalidation_job(job_id, "completed_human", {key: value for key, value in payload.items() if key not in {"job_id", "run_id", "test_id", "created_at", "updated_at", "status"}}, event="proposal_human_relevance_confirmed")
        return self.get_revalidation_job(run_id, job_id)

    def _passing_preview(self, run_id: str, proposal: dict[str, Any]) -> dict[str, Any] | None:
        fingerprint = digest(proposal["proposed_code"].encode())
        for record in self.execution_results(run_id):
            result = record["result"]
            if proposal["id"] in record["proposal_ids"] and result.get("preview_code_fingerprints", {}).get(proposal["id"]) == fingerprint and result.get("preview_code_revisions", {}).get(proposal["id"], 0) == proposal.get("code_revision", 0) and any(case.get("generated") and case.get("name", "").split("[", 1)[0].split("::")[-1] == proposal["name"] and case.get("status") == "passed" for case in result.get("test_cases", [])):
                return result
        return None

    @staticmethod
    def _candidate_manifest(proposals: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        manifest = [{
            "id": item["id"],
            "code_fingerprint": digest(item["proposed_code"].encode("utf-8")),
            "code_revision": int(item.get("code_revision", 0)),
            "target": item.get("target", ""),
        } for item in sorted(proposals, key=lambda proposal: proposal["id"])]
        fingerprint = digest(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        return fingerprint, manifest

    def _latest_candidate_validation(self, run_id: str, proposals: list[dict[str, Any]]) -> dict[str, Any] | None:
        accepted = [item for item in proposals if item.get("decision") == "accepted" and item.get("status") not in {"unchanged", "applied", "deleted"}]
        if not accepted:
            return None
        fingerprint, _ = self._candidate_manifest(accepted)
        with self.store.connect() as db:
            rows = db.execute("SELECT payload FROM execution_results WHERE run_id=? ORDER BY created_at DESC", (run_id,)).fetchall()
        for row in rows:
            result = json.loads(row["payload"])
            review = result.get("candidate_validation")
            if review and review.get("candidate_fingerprint") == fingerprint:
                return review
        return None

    def validate_candidate(self, run_id: str, timeout: int = 180) -> dict[str, Any]:
        """Execute the exact currently accepted proposal set together and save its versioned decision evidence."""
        run = self.get_run(run_id)
        self._require_current_workspace(run)
        accepted = [item for item in run["proposals"] if item.get("decision") == "accepted" and item.get("status") not in {"unchanged", "applied", "deleted"}]
        if not accepted:
            raise HTTPException(409, "Accept at least one test proposal before validating the candidate set.")
        fingerprint, manifest = self._candidate_manifest(accepted)
        cached_review = run.get("candidate_validation")
        if (cached_review and cached_review.get("candidate_fingerprint") == fingerprint
                and cached_review.get("status") == "passed" and cached_review.get("accepted") is True):
            with self.store.connect() as db:
                cached_row = db.execute("SELECT payload FROM execution_results WHERE id=? AND run_id=?",
                                        (cached_review.get("execution_result_id"), run_id)).fetchone()
            if cached_row:
                return {**cached_review, "cached": True, "execution": json.loads(cached_row["payload"])}
        run_critic = (run.get("report") or {}).get("critic") or {}
        run_execution = (run.get("report") or {}).get("execution") or {}
        run_passed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                      [*run_critic.get("generated_passed_tests", []), *run_execution.get("generated_passed_tests", [])]}
        run_failed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                      [*run_critic.get("generated_failed_tests", []), *run_execution.get("generated_failed_tests", [])]}
        for proposal in accepted:
            validation = proposal.get("critic_validation") or {}
            fingerprint_code = digest(proposal["proposed_code"].encode("utf-8"))
            individual_current = (validation.get("accepted") is True
                                  and validation.get("revision") == proposal.get("code_revision", 0)
                                  and validation.get("fingerprint") == fingerprint_code)
            modified = bool(proposal.get("manual_edit") or proposal.get("proposed_code") != proposal.get("ai_generated_code", proposal.get("proposed_code")))
            initial_current = (not modified and run.get("status") == "completed" and run_critic.get("accepted") is True
                               and run_execution.get("exit_code") == 0 and proposal.get("name") in run_passed
                               and proposal.get("name") not in run_failed)
            if individual_current:
                if not self._passing_preview(run_id, proposal):
                    raise HTTPException(409, f"Run the latest version of {proposal.get('name', proposal['id'])} successfully before group validation.")
            elif not initial_current:
                action = "Revalidate relevance" if self._passing_preview(run_id, proposal) else "Run this test, then revalidate relevance"
                raise HTTPException(409, f"{action} for {proposal.get('name', proposal['id'])} before group validation.")
        result = self.preview(run_id, [item["id"] for item in accepted], timeout=max(1, min(1800, int(timeout))))
        generated_cases = [case for case in result.get("test_cases", []) if case.get("generated")]
        cases_by_name: dict[str, list[dict[str, Any]]] = {}
        for case in generated_cases:
            case_name = case.get("name", "").split("[", 1)[0].split("::")[-1]
            cases_by_name.setdefault(case_name, []).append(case)
        per_test = {}
        for proposal in accepted:
            cases = cases_by_name.get(proposal.get("name"), [])
            case = next((item for item in cases if item.get("status") != "passed"), cases[0] if cases else None)
            per_test[proposal["id"]] = {
                "name": proposal.get("name"), "status": case.get("status", "not_collected") if case else "not_collected",
                "parameterized_cases": len(cases),
                "phase": case.get("phase") if case else "collection_or_mapping_error",
                "failure_category": case.get("failure_category") if case else "unresolved",
            }
        passed = sum(item["status"] == "passed" for item in per_test.values())
        total = len(accepted)
        pass_rate = round(100 * passed / max(1, total), 2)
        test_nodes = []
        assertions = 0
        weak_assertions = 0
        meaningful_tests = 0
        for proposal in accepted:
            try:
                tree = ast.parse(proposal.get("proposed_code", ""))
            except SyntaxError:
                continue
            nodes = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
            test_nodes.extend(nodes)
        for test in test_nodes:
            assertions_in_test = [node for node in ast.walk(test) if isinstance(node, ast.Assert)]
            assertions += len(assertions_in_test)
            strong = False
            for assertion in assertions_in_test:
                expr = assertion.test
                weak = isinstance(expr, ast.Constant) and expr.value is True
                weak = weak or isinstance(expr, ast.Compare) and all(isinstance(part, ast.Constant) for part in [expr.left, *expr.comparators])
                weak_assertions += int(weak)
                strong = strong or not weak
            meaningful_tests += int(strong)
        execution_score = round(100 * pass_rate / 100, 2)
        assertion_ratio = min(1.0, assertions / max(1, len(test_nodes)))
        meaningful_ratio = meaningful_tests / max(1, len(test_nodes))
        technical_score = round(100 * (0.45 * (pass_rate / 100) + 0.35 * assertion_ratio + 0.20 * meaningful_ratio), 2)
        run_critic = (run.get("report") or {}).get("critic") or {}
        semantic_scores = []
        semantic_sources = {}
        for proposal in accepted:
            modified = bool(proposal.get("manual_edit") or proposal.get("proposed_code") != proposal.get("ai_generated_code", proposal.get("proposed_code")))
            validation = proposal.get("critic_validation") or {}
            if validation.get("accepted") is True and validation.get("revision") == proposal.get("code_revision", 0) and validation.get("fingerprint") == digest(proposal["proposed_code"].encode("utf-8")) and isinstance(validation.get("score"), (int, float)):
                semantic_scores.append(float(validation["score"]))
                semantic_sources[proposal["id"]] = "individual_revalidation"
            elif not modified and run_critic.get("accepted") is True and isinstance(run_critic.get("semantic_score"), (int, float)):
                semantic_scores.append(float(run_critic["semantic_score"]))
                semantic_sources[proposal["id"]] = "unchanged_initial_candidate_review"
            else:
                semantic_sources[proposal["id"]] = "not_individually_scored"
        candidate_semantic_score = round(sum(semantic_scores) / len(semantic_scores), 2) if len(semantic_scores) == total else None
        candidate_score = round(0.75 * technical_score + 0.25 * candidate_semantic_score, 2) if candidate_semantic_score is not None else None
        valid = result.get("exit_code") == 0 and passed == total and all(item.get("status") == "passed" for item in per_test.values())
        review = {
            "status": "passed" if valid else "failed",
            "accepted": valid,
            "candidate_fingerprint": fingerprint,
            "manifest": manifest,
            "proposal_ids": [item["id"] for item in accepted],
            "validated_at": now(),
            "execution_result_id": result.get("id"),
            "execution_pass_rate": pass_rate,
            "candidate_technical_score": technical_score,
            "candidate_semantic_score": candidate_semantic_score,
            "candidate_score": candidate_score,
            "score_components": {"execution_pass_rate": pass_rate, "assertions_per_test_ratio": round(assertion_ratio * 100, 2),
                                 "meaningful_test_ratio": round(meaningful_ratio * 100, 2), "technical_weights": {"execution": 0.45, "assertions": 0.35, "meaningful_tests": 0.20},
                                 "global_weights": {"technical": 0.75, "semantic": 0.25}},
            "score_note": "Technical = 45% per-test Docker pass rate + 35% capped assertions/test + 20% tests with non-trivial assertions. Global = 75% technical + 25% semantic. Global stays null until each accepted test has current individual relevance or inherited approval and score.",
            "historical_run_score": run_critic.get("score"),
            "individual_relevance_sources": semantic_sources,
            "line_coverage": (result.get("coverage") or {}).get("totals", {}).get("percent_covered"),
            "branch_coverage": (result.get("coverage") or {}).get("totals", {}).get("percent_branches_covered"),
            "assertions": assertions,
            "weak_assertions": weak_assertions,
            "mutation_score": None,
            "mutation_status": "not_run_for_candidate",
            "tests": per_test,
            "error": None if valid else "The exact accepted candidate did not pass completely in the grouped Docker preview.",
        }
        result["candidate_validation"] = review
        result["candidate_manifest_fingerprint"] = fingerprint
        with self.store.connect() as db:
            db.execute("UPDATE execution_results SET payload=? WHERE id=?", (json.dumps(result, ensure_ascii=False), result["id"]))
        self.store.audit(run_id, "candidate_validation_finished", {"candidate_fingerprint": fingerprint, "status": review["status"], "proposal_ids": review["proposal_ids"], "candidate_score": candidate_score, "result_id": result["id"]})
        return {**review, "execution": result}

    def _run_revalidation(self, job_id: str, run_id: str, test_id: str, cancel: threading.Event):
        started = time.monotonic()
        acquired = False
        try:
            while not cancel.is_set() and not acquired:
                acquired = self.revalidation_semaphore.acquire(timeout=.2)
            if cancel.is_set(): return
            run = self.get_run(run_id)
            proposal = next((item for item in run["proposals"] if item["id"] == test_id), None)
            if not proposal: raise ValueError("Proposal not found")
            code = proposal["proposed_code"]
            fingerprint = digest(code.encode())
            evidence = self._passing_preview(run_id, proposal)
            if not evidence: raise ValueError("Latest version has no successful Docker preview")
            deterministic = self._deterministic_relevance(run, proposal, evidence)
            payload = {"revision": proposal.get("code_revision", 0), "fingerprint": fingerprint, "progress": 25, "phase": "deterministic_review", "deterministic": deterministic, "logs": ["Vérification AST, assertions, exécution et doublons terminée."]}
            self._save_revalidation_job(job_id, "running", payload, event="proposal_revalidation_progress")
            if cancel.is_set(): return
            if not deterministic["eligible"]:
                validation = {"revision": payload["revision"], "fingerprint": fingerprint, "accepted": False, "method": "deterministic_block", "deterministic": deterministic, "summary": "Les preuves déterministes ne permettent pas la validation." , "validated_at": now()}
                proposal["critic_validation"] = validation
                with self.store.connect() as db: db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, test_id))
                payload.update({"progress": 100, "phase": "deterministic_block", "validation": validation, "logs": [*payload["logs"], "Revalidation bloquée par les preuves déterministes."]})
                self._save_revalidation_job(job_id, "completed", payload, event="proposal_revalidation_finished")
                return
            payload.update({"progress": 45, "phase": "semantic_critic", "logs": [*payload["logs"], "Critique-Pertinence examine uniquement le test ciblé et son contexte source."]})
            self._save_revalidation_job(job_id, "running", payload, event="critic_revalidation_started")
            project = self.authorize_project(run["project"])
            source_context = self._targeted_source_context(project, proposal, code)
            if cancel.is_set(): return
            prompt = self._relevance_prompt(proposal, code, source_context, evidence, deterministic)
            payload.update({"progress": 65, "prompt_chars": len(prompt), "source_chars": len(source_context), "logs": [*payload["logs"], f"Prompt ciblé: {len(prompt)} caractères; contexte source: {len(source_context)} caractères."]})
            self._save_revalidation_job(job_id, "running", payload, event="proposal_revalidation_progress")
            report = run.get("report") or {}
            from tools.critic_schema import validate_critic_response
            from tools.critic_schema import critic_response_json_schema
            from tools.ollama_json import ask_llm_json
            configuration = report.get("configuration") or {}
            critic_profile = (configuration.get("agent_profiles") or {}).get("critic", {})
            revalidation_timeout = max(30, min(1800, int(critic_profile.get("timeout_seconds") or configuration.get("llm_timeout_seconds") or os.getenv("SMARTTEST_REVALIDATION_TIMEOUT_SECONDS", "300"))))
            raw = ask_llm_json(
                prompt, timeout_seconds=revalidation_timeout, wall_timeout_seconds=revalidation_timeout,
                max_output_tokens=int(critic_profile.get("max_output_tokens") or 300),
                model_name=critic_profile.get("model", configuration.get("llm_model", report.get("model"))),
                provider=critic_profile.get("provider", configuration.get("llm_provider", "ollama")),
                base_url=critic_profile.get("base_url", configuration.get("llm_base_url")),
                api_key_env=critic_profile.get("api_key_env", configuration.get("llm_api_key_env", "SMARTTEST_DESKTOP_API_KEY")),
                api_key_ref=critic_profile.get("api_key_ref", configuration.get("llm_api_key_ref", "desktop-default")),
                temperature=critic_profile.get("temperature", configuration.get("llm_temperature", 0)),
                top_p=critic_profile.get("top_p", configuration.get("llm_top_p")),
                num_ctx=critic_profile.get("num_ctx"), num_thread=critic_profile.get("num_thread"),
                keep_alive=critic_profile.get("keep_alive"), json_schema=critic_response_json_schema(), cancel_event=cancel,
            )
            if cancel.is_set(): return
            critic = validate_critic_response(raw, code, evidence, source_context=source_context)
            minimum = (report.get("critic") or {}).get("semantic_minimum_score", 70)
            blockers = any(issue.get("severity") in {"critical", "major"} and issue.get("category") in {"test_defect", "source_defect", "environment_defect"} for issue in critic["issues"])
            validation = {"revision": proposal.get("code_revision", 0), "fingerprint": fingerprint, "accepted": critic["score"] >= minimum and not blockers and not critic["uncertain_issues"], "method": "semantic_critic", "llm_status": "completed", "score": critic["score"], "dimensions": critic["dimensions"], "dimension_justifications": critic["dimension_justifications"], "issues": critic["issues"], "unsupported_issues": critic["unsupported_issues"], "summary": critic["summary"], "deterministic": deterministic, "duration_seconds": round(time.monotonic() - started, 2), "validated_at": now()}
            current = next((item for item in self.proposals(run_id) if item["id"] == test_id), None)
            if not current or current.get("code_revision", 0) != proposal.get("code_revision", 0) or digest(current["proposed_code"].encode()) != fingerprint:
                payload.update({"progress": 100, "phase": "stale", "logs": [*payload["logs"], "Le test a changé pendant la revalidation; cette réponse périmée est ignorée."]})
                self._save_revalidation_job(job_id, "stale", payload, event="proposal_revalidation_stale")
                return
            current["critic_validation"] = validation
            with self.store.connect() as db: db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(current, ensure_ascii=False), run_id, test_id))
            payload.update({"progress": 100, "phase": "completed", "validation": validation, "duration_seconds": validation["duration_seconds"], "logs": [*payload["logs"], f"Revalidation terminée en {validation['duration_seconds']} s · score {validation['score']}."]})
            self._save_revalidation_job(job_id, "completed", payload, event="proposal_critic_revalidated")
        except InterruptedError as exc:
            if cancel.is_set(): return
            self._llm_unavailable(job_id, run_id, test_id, str(exc), started)
        except Exception as exc:
            from httpx import TimeoutException
            if cancel.is_set(): return
            if isinstance(exc, (TimeoutError, TimeoutException, ConnectionError, OSError)) or exc.__class__.__module__.startswith(("httpx", "httpcore")):
                self._llm_unavailable(job_id, run_id, test_id, f"{type(exc).__name__}: {exc}", started)
            else:
                self._llm_unavailable(job_id, run_id, test_id, f"Critic error: {type(exc).__name__}: {exc}", started)
        finally:
            if acquired: self.revalidation_semaphore.release()
            with self.lock: self.revalidation_cancellations.pop(job_id, None)
            self.llm_workload_lock.release()

    def _llm_unavailable(self, job_id: str, run_id: str, test_id: str, error: str, started: float):
        job = self.get_revalidation_job(run_id, job_id)
        if job["status"] == "cancelled": return
        payload = {key: value for key, value in job.items() if key not in {"job_id", "run_id", "test_id", "created_at", "updated_at", "status"}}
        if not (payload.get("deterministic") or {}).get("eligible"):
            payload.update({"phase": "failed", "progress": 100, "llm_error": error[:1200], "duration_seconds": round(time.monotonic() - started, 2), "logs": [*payload.get("logs", []), error[:500]]})
            self._save_revalidation_job(job_id, "failed", payload, event="proposal_revalidation_failed")
            return
        payload.update({"phase": "human_review_required", "progress": 100, "llm_error": error[:1200], "duration_seconds": round(time.monotonic() - started, 2), "logs": [*payload.get("logs", []), f"Critique sémantique indisponible : {error[:500]}", "Les preuves déterministes sont conservées; confirmation humaine explicite disponible."]})
        validation = {"revision": job["revision"], "fingerprint": job["fingerprint"], "accepted": False, "method": "deterministic_pending_human", "llm_status": "unavailable", "deterministic": job.get("deterministic"), "llm_error": error[:1200], "duration_seconds": payload["duration_seconds"], "summary": "Pertinence en attente d’une confirmation humaine.", "validated_at": now()}
        with self.store.connect() as db:
            row = db.execute("SELECT payload FROM proposals WHERE run_id=? AND test_id=?", (run_id, test_id)).fetchone()
            if row:
                proposal = json.loads(row[0])
                if proposal.get("code_revision", 0) == job["revision"] and digest(proposal["proposed_code"].encode()) == job["fingerprint"]:
                    proposal["critic_validation"] = validation
                    db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, test_id))
        payload["validation"] = validation
        self._save_revalidation_job(job_id, "human_review_required", payload, event="proposal_revalidation_llm_unavailable")

    def _deterministic_relevance(self, run: dict[str, Any], proposal: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
        tree = ast.parse(proposal["proposed_code"])
        tests = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
        assertions = sum(isinstance(node, ast.Assert) or isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "raises" for test in tests for node in ast.walk(test))
        normalized = []
        for test in tests:
            clone = ast.fix_missing_locations(ast.parse(ast.unparse(test)))
            for node in ast.walk(clone):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)): node.name = "test_case"
            normalized.append(ast.dump(clone, include_attributes=False))
        duplicates = []
        project = self.authorize_project(run["project"])
        for path in (project / "tests").rglob("test_*.py") if (project / "tests").is_dir() else []:
            try:
                if path.is_symlink() or path == project / proposal.get("target", "") or path.stat().st_size > 200_000: continue
            except OSError: continue
            try:
                for record in parse_tests(path.read_text(encoding="utf-8", errors="replace"), str(path)):
                    prior_tree = ast.parse(record["code"])
                    for node in ast.walk(prior_tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)): node.name = "test_case"
                    prior = ast.dump(prior_tree, include_attributes=False)
                    if prior in normalized: duplicates.append(record["id"])
            except (HTTPException, OSError, SyntaxError): continue
        case = next((item for item in evidence.get("test_cases", []) if item.get("generated") and item.get("name", "").split("[", 1)[0].split("::")[-1] == proposal["name"]), {})
        coverage = evidence.get("coverage")
        if isinstance(coverage, dict): coverage = (coverage.get("totals") or {}).get("percent_covered")
        return {"syntax_valid": True, "test_count": len(tests), "assertions": assertions, "duplicate_tests": sorted(set(duplicates)), "pytest_passed": case.get("status") == "passed", "suite_exit_code": evidence.get("exit_code"), "coverage": coverage, "eligible": bool(tests) and assertions > 0 and not duplicates and case.get("status") == "passed"}

    def _targeted_source_context(self, project: Path, proposal: dict[str, Any], code: str) -> str:
        try:
            tree = ast.parse(code)
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        except SyntaxError: return ""
        blocks = []
        scanned = 0
        for path in project.rglob("*.py"):
            if path.is_symlink() or any(part in {".git", ".venv", "venv", "site-packages", "node_modules", "tests", "__pycache__"} for part in path.parts): continue
            scanned += 1
            if scanned > 500: break
            try:
                if path.stat().st_size > 150_000: continue
            except OSError: continue
            try: tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError): continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
                    snippet = "\n".join(lines[node.lineno - 1:getattr(node, "end_lineno", node.lineno)])
                    blocks.append(f"# {path.relative_to(project).as_posix()}\n{snippet[:1800]}")
                    if sum(map(len, blocks)) >= 6000: break
            if sum(map(len, blocks)) >= 6000: break
        return "\n\n".join(blocks)[:6000]

    @staticmethod
    def _relevance_prompt(proposal: dict[str, Any], code: str, source: str, evidence: dict[str, Any], deterministic: dict[str, Any]) -> str:
        test_case = next((case for case in evidence.get("test_cases", []) if case.get("generated") and case.get("name", "").split("[", 1)[0].split("::")[-1] == proposal["name"]), {})
        compact_evidence = {
            "suite_exit_code": evidence.get("exit_code"),
            "execution_status": evidence.get("execution_status"),
            "test_case": {
                "name": test_case.get("name", proposal["name"]),
                "status": test_case.get("status"),
                "duration_seconds": test_case.get("duration_seconds"),
                "message": str(test_case.get("message") or "")[:300],
            },
        }
        return ("You are Critique-Pertinence. Review only this one pytest test for semantic relevance against the source. Other tests in the same Docker run may fail: judge this named test by its own pytest case status and do not treat the suite exit code as this test's failure. Do not infer semantic correctness from passing execution or coverage. Return only JSON: {\"dimensions\":{\"contract\":0-25,\"assertions\":0-25,\"edge_cases\":0-25,\"independence\":0-25},\"dimension_justifications\":{\"contract\":\"brief evidence\",\"assertions\":\"brief evidence\",\"edge_cases\":\"brief evidence\",\"independence\":\"brief evidence\"},\"issues\":[{\"test_name\":\"exact test name\",\"severity\":\"critical|major|minor\",\"category\":\"test_defect|source_defect|environment_defect|contract_uncertainty\",\"evidence\":\"exact substring from test or execution\",\"reason\":\"factual\",\"suggestion\":\"action\"}],\"summary\":\"short\",\"feedback_for_generator\":[],\"feedback_for_analyst\":[],\"next_iteration_strategy\":\"short\"}. Python computes the global score as the sum of dimensions; do not return a score. Use [] if no grounded issue.\n"
                f"TEST {proposal['name']}:\n{code[:3500]}\nSOURCE (only referenced definitions):\n{source[:6000]}\n"
                f"LATEST PASSING PYTEST EVIDENCE:\n{json.dumps(compact_evidence, ensure_ascii=False, separators=(',', ':'))[:800]}\n"
                f"DETERMINISTIC CHECKS:\n{json.dumps(deterministic, ensure_ascii=False)}\nTotal prompt bounded to one test and relevant evidence; cite exact evidence.")

    def _revalidation_events(self, audit: list[dict[str, Any]]) -> list[dict[str, Any]]:
        actions = {"proposal_revalidation_started": "started", "proposal_revalidation_progress": "partial", "critic_revalidation_started": "started", "proposal_critic_revalidated": "completed", "proposal_revalidation_llm_unavailable": "partial", "proposal_revalidation_cancelled": "cancelled", "proposal_human_relevance_confirmed": "completed", "proposal_revalidation_finished": "completed", "proposal_revalidation_failed": "failed", "proposal_revalidation_stale": "cancelled"}
        return [{"timestamp": event["created_at"], "node": "critic", "status": actions[event["action"]], "detail": f"{event['action']} · {event['payload'].get('test_id', '')} · {event['payload'].get('phase', '')}", "role": "Critique-Pertinence", "output_summary": event["payload"], "revalidation": True} for event in audit if event["action"] in actions]

    def decide(self, run_id: str, test_id: str, decision: str, code: str | None = None, confirm_delete: bool = False) -> dict[str, Any]:
        if decision not in {"accepted", "rejected", "pending"}:
            raise HTTPException(422, "Decision must be accepted, rejected or pending")
        with self.store.connect() as db:
            row = db.execute("SELECT payload FROM proposals WHERE run_id=? AND test_id=?", (run_id, test_id)).fetchone()
            if not row: raise HTTPException(404, "Test proposal not found")
            proposal = json.loads(row[0])
            if proposal.get("status") == "applied":
                raise HTTPException(409, "An applied test cannot be reviewed again in this run.")
            if proposal["status"] == "unchanged":
                raise HTTPException(409, "Unchanged tests are not proposals to apply")
            if decision == "accepted" and proposal["status"] == "deleted" and not confirm_delete:
                raise HTTPException(409, "Deletion requires explicit confirmation")
            if proposal["status"] == "deleted" and decision == "accepted":
                proposal["delete_confirmed"] = True
            if code is not None:
                records = parse_tests(code, proposal["target"])
                if len(records) != 1:
                    raise HTTPException(422, "Edit exactly one pytest test function per proposal")
                if records[0]["id"] != proposal["id"].split("::")[-1]:
                    raise HTTPException(422, "Manual edits must keep the original test name")
                if records[0]["code"] != proposal["proposed_code"]:
                    raise HTTPException(409, "Save manual edits through the versioned proposal endpoint before deciding.")
                if decision == "accepted":
                    self._require_passing_validation(run_id, proposal, records[0]["code"])
            elif decision == "accepted":
                self._require_passing_validation(run_id, proposal, None)
            proposal["decision"] = decision
            db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, test_id))
        self.store.audit(run_id, "proposal_decided", {"test_id": test_id, "decision": decision, "manual": bool(code)})
        return proposal

    def _require_passing_validation(self, run_id: str, proposal: dict[str, Any], code: str | None) -> None:
        """Require current per-test semantic and Docker evidence, regardless of other test outcomes."""
        run = self.get_run(run_id)
        self._require_current_workspace(run)
        name = proposal.get("name") or proposal.get("id", "").split("::")[-1]
        modified = bool(proposal.get("manual_edit") or proposal.get("proposed_code") != proposal.get("ai_generated_code", proposal.get("proposed_code")))
        fingerprint = digest(proposal["proposed_code"].encode("utf-8"))
        validation = proposal.get("critic_validation") or {}
        individual_current = (
            validation.get("accepted") is True
            and validation.get("revision") == proposal.get("code_revision", 0)
            and validation.get("fingerprint") == fingerprint
        )
        if individual_current:
            if not self._passing_preview(run_id, proposal):
                raise HTTPException(409, "The exact latest test version must have a passing Docker result before acceptance.")
            return
        if modified:
            raise HTTPException(409, "The latest human-modified version must pass relevance revalidation and Docker before acceptance.")
        report = run.get("report") or {}
        critic = report.get("critic") or {}
        execution = report.get("execution") or {}
        passed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                  [*critic.get("generated_passed_tests", []), *execution.get("generated_passed_tests", [])]}
        failed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                  [*critic.get("generated_failed_tests", []), *execution.get("generated_failed_tests", [])]}
        if (run.get("status") == "completed" and critic.get("accepted") is True
                and execution.get("exit_code") == 0 and name in passed and name not in failed):
            return
        raise HTTPException(409, "This test needs a passing Docker execution and current individual relevance validation before acceptance.")

    def apply(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            return self._apply_locked(run_id)

    def _apply_locked(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        self._require_current_workspace(run)
        if run["status"] not in {"completed", "failed"}:
            raise HTTPException(409, "Wait for the pipeline to finish before applying tests")
        project = self.authorize_project(run["project"])
        proposals = [p for p in run["proposals"] if p["decision"] == "accepted" and p["status"] not in {"unchanged", "applied", "deleted"}]
        if not proposals:
            previously_applied = [p for p in run["proposals"] if p.get("status") == "applied"]
            if previously_applied:
                previous = next((event["payload"] for event in reversed(run.get("audit", [])) if event["action"] == "apply_completed"), {})
                return {"status": "already_applied", "files": [], "tests": [], "applied_tests": previous.get("applied_tests", []), "snapshot": previous.get("snapshot"), "verification": previous.get("verification")}
            raise HTTPException(409, "No accepted test proposals to apply")
        fingerprint, _ = self._candidate_manifest(proposals)
        candidate_validation = run.get("candidate_validation") or {}
        if (candidate_validation.get("status") != "passed"
                or candidate_validation.get("accepted") is not True
                or candidate_validation.get("candidate_fingerprint") != fingerprint
                or set(candidate_validation.get("proposal_ids", [])) != {item["id"] for item in proposals}):
            raise HTTPException(409, "Validate the exact accepted test set together in Docker before Apply. Any edit or decision change makes that validation stale.")
        current_tests, current_files = test_index(project)
        touched: dict[str, bytes] = {}
        additions: dict[str, list[dict[str, Any]]] = {}
        for proposal in proposals:
            target = safe_path(project, proposal["target"])
            current_bytes = target.read_bytes() if target.is_file() else b""
            expected_file_hash = proposal.get("target_file_fingerprint")
            if expected_file_hash is not None and digest(current_bytes) != expected_file_hash:
                raise HTTPException(409, f"Workspace conflict: {proposal['target']} changed since review began")
            if proposal["status"] == "new" and target.exists() and expected_file_hash is None:
                raise HTTPException(409, f"Workspace conflict: {proposal['target']} was created after review began")
            if proposal["status"] in {"modified", "deleted"}:
                current = current_tests.get(proposal["id"])
                if not current or current["fingerprint"] != proposal.get("source_fingerprint"):
                    raise HTTPException(409, f"Test conflict: {proposal['id']} changed in the workspace")
            if proposal["status"] == "new":
                additions.setdefault(proposal["target"], []).append(proposal)
                if target.exists():
                    touched[proposal["target"]] = current_bytes
            else:
                touched[proposal["target"]] = current_bytes
        planned: dict[str, bytes] = {}
        for relative, items in additions.items():
            combined = "\n\n".join(dict.fromkeys(imp for item in items for imp in item.get("imports", [])))
            body = "\n\n".join(item["proposed_code"] for item in items)
            original_text = touched.get(relative, b"").decode("utf-8")
            present_imports = set()
            if original_text:
                try:
                    present_imports = {ast.unparse(node) for node in ast.parse(original_text).body if isinstance(node, (ast.Import, ast.ImportFrom))}
                except SyntaxError as exc:
                    raise HTTPException(409, f"Target test file has invalid syntax: {relative}") from exc
            missing_imports = [line for line in combined.splitlines() if line not in present_imports]
            prefix = ("\n".join(missing_imports) + "\n\n") if missing_imports else ""
            separator = "\n\n" if original_text.strip() else ""
            merged = original_text.rstrip() + separator + prefix + body + "\n"
            parse_tests(merged, relative)
            planned[relative] = merged.encode("utf-8")
        for relative, original in touched.items():
            # A file can receive both new proposals and replacements/deletions.
            # Start from the staged addition merge so later edits do not
            # overwrite the new tests with the original workspace bytes.
            source = planned.get(relative, original).decode("utf-8")
            records = parse_tests(source, relative)
            lines = source.splitlines()
            replacements = []
            for proposal in proposals:
                if proposal["target"] != relative: continue
                record = next((item for item in records if item["id"] == proposal["id"]), None)
                if not record: continue
                replacement = "" if proposal["status"] == "deleted" else proposal["proposed_code"]
                original_indent = record["code"][:len(record["code"]) - len(record["code"].lstrip())]
                if original_indent and replacement and not replacement.startswith(original_indent):
                    replacement = textwrap.indent(textwrap.dedent(replacement), original_indent)
                replacements.append((record["lineno"], record["end_lineno"], replacement))
            for start, end, code in sorted(replacements, reverse=True):
                lines[start - 1:end] = code.splitlines()
            source_after_tests = "\n".join(lines).rstrip() + "\n"
            proposed_imports = list(dict.fromkeys(
                imp for item in proposals if item["target"] == relative for imp in item.get("imports", [])
            ))
            merged = _merge_imports(source_after_tests, proposed_imports)
            parse_tests(merged, relative)
            planned[relative] = merged.encode("utf-8")
        snapshot_before = self._snapshot(run_id, project, "before_apply", list(planned))
        written = []
        try:
            for relative, content in planned.items():
                target = safe_path(project, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.read_bytes() != touched.get(relative, target.read_bytes()):
                    raise HTTPException(409, f"Workspace conflict: {relative} changed immediately before apply")
                written.append(relative)
                target.write_bytes(content)
                if target.read_bytes() != content:
                    raise OSError(f"Post-write verification failed for {relative}")
        except Exception as exc:
            for relative in reversed(written):
                target = safe_path(project, relative)
                if relative in touched: target.write_bytes(touched[relative])
                elif target.exists(): target.unlink()
            self.store.audit(run_id, "apply_rollback", {"error": str(exc), "files": written, "snapshot": snapshot_before})
            if isinstance(exc, HTTPException): raise
            raise HTTPException(500, f"Apply failed and rollback was attempted: {exc}") from exc
        self._snapshot(run_id, project, "after_apply", list(planned))
        source_status_by_id = {proposal["id"]: proposal.get("status") for proposal in proposals}
        with self.store.connect() as db:
            for proposal in proposals:
                proposal["status"] = "applied" if proposal["status"] != "deleted" else "deleted"
                db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, proposal["id"]))
        verification_result = None
        verification_id = None
        try:
            from sandbox.generic_runner import run_in_docker
            from tools.project_intelligence import resolve_runner_environment
            image = (run.get("report", {}).get("configuration") or {}).get("docker_image") or "smarttest-runner:latest"
            verification_result = run_in_docker(project, self.data_dir / "apply-verification" / run_id / uuid.uuid4().hex,
                                                "", timeout_seconds=180, image=image,
                                                environment=resolve_runner_environment(project, run.get("run_dir")).get("values", {}),
                                                project_intelligence=self.read_json(Path(run["run_dir"]) / "project_intelligence.json", {}))
        except Exception as exc:
            verification_result = {"exit_code": None, "execution_status": "runner_error", "output": f"Post-Apply Docker verification failed: {type(exc).__name__}: {exc}", "test_cases": [], "coverage": None}
        verification_result["source"] = "apply_verification"
        verification_result["applied_files"] = written
        verification_id = uuid.uuid4().hex
        applied_ids = [item["id"] for item in proposals]
        with self.store.connect() as db:
            db.execute("INSERT INTO execution_results(id,run_id,created_at,proposal_ids,payload) VALUES(?,?,?,?,?)",
                       (verification_id, run_id, now(), json.dumps(applied_ids), json.dumps(verification_result, ensure_ascii=False)))
        case_by_name: dict[str, list[dict[str, Any]]] = {}
        for case in verification_result.get("test_cases", []):
            normalized = case.get("name", "").split("[", 1)[0].split("::")[-1]
            case_by_name.setdefault(normalized, []).append(case)
        applied_tests = [{
            "id": proposal["id"], "name": proposal.get("name", proposal["id"]), "destination": proposal["target"],
            "origin": "human_modified" if proposal.get("manual_edit") or proposal.get("proposed_code") != proposal.get("ai_generated_code", proposal.get("proposed_code")) else "ai_generated",
            "test_type": proposal.get("test_type", "unclassified"),
            "code_revision": int(proposal.get("code_revision", 0)),
            "source_status": source_status_by_id.get(proposal["id"]),
            "status": next((case.get("status") for case in case_by_name.get(proposal.get("name"), []) if case.get("status") != "passed"),
                           "passed" if case_by_name.get(proposal.get("name")) else "not_collected"),
        } for proposal in proposals]
        verification_result["applied_tests"] = applied_tests
        with self.store.connect() as db:
            db.execute("UPDATE execution_results SET payload=? WHERE id=?", (json.dumps(verification_result, ensure_ascii=False), verification_id))
        verification = {"result_id": verification_id, "status": verification_result.get("execution_status"),
                        "exit_code": verification_result.get("exit_code"), "passed": verification_result.get("passed"),
                        "failed": verification_result.get("failed"), "duration_seconds": verification_result.get("duration_seconds"),
                        "coverage": verification_result.get("coverage"), "output": verification_result.get("output", "")[-12000:],
                        "candidate_scores": {
                            key: candidate_validation.get(key) for key in (
                                "line_coverage", "branch_coverage", "candidate_technical_score",
                                "candidate_semantic_score", "candidate_score", "score_components", "score_note",
                            )
                        },
                        "tests": applied_tests}
        self.store.audit(run_id, "apply_completed", {"files": written, "tests": applied_ids, "applied_tests": applied_tests,
                                                       "snapshot": snapshot_before, "verification": verification})
        return {"status": "applied", "files": written, "tests": applied_ids, "applied_tests": applied_tests,
                "verification": verification, "snapshot": snapshot_before}

    def _snapshot(self, run_id: str, project: Path, kind: str, files: list[str]) -> str:
        snapshot_id = uuid.uuid4().hex
        folder = self.data_dir / "snapshots" / snapshot_id
        folder.mkdir(parents=True, exist_ok=False)
        manifest: dict[str, Any] = {}
        for relative in files:
            path = safe_path(project, relative)
            if path.is_file():
                content = path.read_bytes()
                dest = folder / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
                manifest[relative] = {"exists": True, "sha256": digest(content)}
            else:
                manifest[relative] = {"exists": False, "sha256": None}
        with self.store.connect() as db:
            db.execute("INSERT INTO snapshots(id,run_id,kind,created_at,manifest) VALUES(?,?,?,?,?)", (snapshot_id, run_id, kind, now(), json.dumps(manifest)))
        return snapshot_id

    def restore(self, snapshot_id: str) -> dict[str, Any]:
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if not row: raise HTTPException(404, "Snapshot not found")
        run = self.get_run(row["run_id"])
        project = self.authorize_project(run["project"])
        manifest = json.loads(row["manifest"])
        data = self.data_dir / "snapshots" / snapshot_id
        for relative, info in manifest.items():
            target = safe_path(project, relative)
            if info["exists"]:
                content = safe_path(data, relative, must_exist=True).read_bytes()
                if digest(content) != info["sha256"]: raise HTTPException(500, "Snapshot integrity check failed")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            elif target.exists():
                target.unlink()
        self.store.audit(row["run_id"], "snapshot_restored", {"snapshot": snapshot_id})
        return {"status": "restored", "snapshot": snapshot_id}

    def cancel(self, run_id: str) -> dict[str, str]:
        with self.lock:
            proc = self.processes.get(run_id)
            cancellation = self.run_cancellations.get(run_id)
            if cancellation:
                cancellation.set()
            with self.store.connect() as db:
                row = db.execute("SELECT status,pid FROM runs WHERE id=?", (run_id,)).fetchone()
                if not row:
                    raise HTTPException(404, "Run not found")
                if row["status"] not in {"pending", "queued", "running"}:
                    raise HTTPException(409, "Run is not active")
                pid = proc.pid if proc and proc.poll() is None else row["pid"]
                if pid:
                    self._terminate_pid(int(pid))
                db.execute("UPDATE runs SET status='cancelled',error='Cancelled by user.',pid=NULL WHERE id=?", (run_id,))
        self.store.audit(run_id, "run_cancelled", {"pid": pid, "process_terminated": bool(pid)})
        return {"status": "cancelled"}

    def cancel_active_runs(self) -> dict[str, Any]:
        with self.store.connect() as db:
            active = [row[0] for row in db.execute("SELECT id FROM runs WHERE status IN ('pending','queued','running')")]
        outcomes = []
        for run_id in active:
            try:
                outcomes.append({"run_id": run_id, **self.cancel(run_id)})
            except HTTPException as exc:
                outcomes.append({"run_id": run_id, "status": "error", "detail": exc.detail})
        return {"cancelled": len([item for item in outcomes if item["status"] == "cancelled"]), "runs": outcomes}

    def history(self) -> list[dict[str, Any]]:
        with self.store.connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 200")]
        for row in rows:
            run_dir = Path(row["run_dir"]) if row.get("run_dir") else None
            report = self.read_json(run_dir / "report.json", {}) if run_dir else {}
            critic = report.get("critic") or {}
            execution = report.get("execution") or {}
            timings = report.get("timings") or {}
            row["summary"] = {
                "coverage_before": report.get("coverage_before"),
                "coverage_after": report.get("coverage_after"),
                "combined_coverage_before": report.get("combined_coverage_before"),
                "combined_coverage_after": report.get("combined_coverage_after"),
                "coverage_metric_version": report.get("coverage_metric_version"),
                "generated_tests": critic.get("test_functions"),
                "generated_passed": critic.get("generated_tests_passed"),
                "generated_failed": critic.get("generated_tests_failed"),
                "duration_seconds": timings.get("workflow_wall_seconds", report.get("duration_seconds")),
            }
            with self.store.connect() as db:
                row["human_review"] = dict(db.execute("SELECT SUM(CASE WHEN action='proposal_edit_saved' THEN 1 ELSE 0 END) AS edits, SUM(CASE WHEN action IN ('proposal_preview_finished','candidate_validation_finished','apply_completed') THEN 1 ELSE 0 END) AS executions, SUM(CASE WHEN action='candidate_validation_finished' THEN 1 ELSE 0 END) AS candidate_validations, SUM(CASE WHEN action IN ('proposal_critic_revalidated','proposal_revalidation_llm_unavailable','proposal_human_relevance_confirmed') THEN 1 ELSE 0 END) AS revalidations, MAX(CASE WHEN action IN ('proposal_edit_saved','proposal_preview_finished','candidate_validation_finished','apply_completed','proposal_critic_revalidated','proposal_revalidation_llm_unavailable','proposal_human_relevance_confirmed') THEN created_at END) AS last_activity FROM audit WHERE run_id=?", (row["id"],)).fetchone())
        return rows

    def preview(self, run_id: str, test_ids: list[str] | None = None, timeout: int = 120, code: str | None = None) -> dict[str, Any]:
        from sandbox.generic_runner import run_in_docker
        from tools.project_intelligence import resolve_runner_environment
        run = self.get_run(run_id)
        project = self.authorize_project(run["project"])
        selected = [p for p in run["proposals"] if p.get("status") != "unchanged" and ((not test_ids and p["decision"] != "rejected") or (test_ids and p["id"] in test_ids))]
        if not selected: raise HTTPException(409, "No tests selected for preview")
        if code is not None and len(selected) != 1:
            raise HTTPException(422, "Edited preview accepts exactly one selected proposal.")
        selected_code: dict[str, str] = {}
        if code is not None:
            parsed = parse_tests(code, selected[0]["target"])
            if len(parsed) != 1 or parsed[0]["id"] != selected[0]["id"].split("::")[-1]:
                raise HTTPException(422, "Edited preview must contain exactly the selected test and preserve its name.")
            if parsed[0]["code"] != selected[0]["proposed_code"]:
                raise HTTPException(409, "Save the edited test before running its preview.")
            selected_code[selected[0]["id"]] = parsed[0]["code"]
        imports = list(dict.fromkeys(imp for p in selected for imp in p.get("imports", [])))
        blocks = [
            f"class {item['class_name']}:\n{textwrap.indent(textwrap.dedent(selected_code.get(item['id'], item['proposed_code'])), '    ')}" if item.get("class_name") else selected_code.get(item["id"], item["proposed_code"])
            for item in selected
        ]
        candidate = ("\n".join(imports) + "\n\n" if imports else "") + "\n\n".join(blocks)
        report = run.get("report", {})
        image = (report.get("configuration") or {}).get("docker_image") or "smarttest-runner:latest"
        result = run_in_docker(project, self.data_dir / "previews" / run_id / uuid.uuid4().hex, candidate,
                               timeout_seconds=max(1, min(1800, int(timeout))), image=image,
                               environment=resolve_runner_environment(project, run.get("run_dir")).get("values", {}),
                               project_intelligence=self.read_json(Path(run["run_dir"]) / "project_intelligence.json", {}))
        proposal_ids = [p["id"] for p in selected]
        result["preview_code_fingerprints"] = {
            item["id"]: digest(selected_code.get(item["id"], item["proposed_code"]).encode("utf-8"))
            for item in selected
        }
        result["preview_code_revisions"] = {item["id"]: int(item.get("code_revision", 0)) for item in selected}
        result["review_origin"] = "human_modified" if any(item.get("manual_edit") or item.get("proposed_code") != item.get("ai_generated_code", item.get("proposed_code")) for item in selected) else "ai_generated"
        result["reviewed_tests"] = [{
            "id": item["id"], "name": item.get("name", item["id"]),
            "origin": "human_modified" if item.get("manual_edit") or item.get("proposed_code") != item.get("ai_generated_code", item.get("proposed_code")) else "ai_generated",
            "test_type": item.get("test_type", "unclassified"), "code_revision": int(item.get("code_revision", 0)),
        } for item in selected]
        result_id = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute("INSERT INTO execution_results(id,run_id,created_at,proposal_ids,payload) VALUES(?,?,?,?,?)",
                       (result_id, run_id, now(), json.dumps(proposal_ids), json.dumps(result, ensure_ascii=False)))
        result["id"] = result_id
        result["proposal_ids"] = proposal_ids
        self.store.audit(run_id, "proposal_preview_finished", {"result_id": result_id, "selected": proposal_ids, "revisions": result["preview_code_revisions"], "review_origin": result["review_origin"], "exit_code": result.get("exit_code"), "timed_out": result.get("timed_out")})
        return result

    def execution_results(self, run_id: str) -> list[dict[str, Any]]:
        run = self.get_run(run_id)
        with self.store.connect() as db:
            rows = db.execute("SELECT id,run_id,created_at,proposal_ids,payload FROM execution_results WHERE run_id=? ORDER BY created_at DESC", (run_id,)).fetchall()
        results = []
        for row in rows:
            payload = json.loads(row["payload"])
            results.append({**dict(row), "source": payload.get("source", "preview"), "proposal_ids": json.loads(row["proposal_ids"]), "result": payload})
        run_dir = Path(run["run_dir"]) if run.get("run_dir") else None
        artifacts = sorted(run_dir.glob("**/logs/execution-result.json"), key=lambda path: path.stat().st_mtime, reverse=True) if run_dir and run_dir.is_dir() else []
        for artifact in artifacts:
            execution = self.read_json(artifact, {})
            if not isinstance(execution, dict):
                continue
            tested_cases = [case for case in execution.get("test_cases", []) if case.get("generated")]
            tested_names = {case.get("name", "").split("[", 1)[0] for case in tested_cases}
            if not tested_cases:
                tested_names = set(execution.get("generated_passed_tests", [])) | set(execution.get("generated_failed_tests", []))
            proposal_ids = sorted({
                item["id"] for item in run.get("proposals", [])
                if item["name"] in tested_names or item["id"] in tested_names
            })
            if artifact.name == "execution-result.json" and artifact.parent.parent == run_dir:
                report = run.get("report") or {}
                coverage_report = report.get("coverage_after_report")
                if isinstance(coverage_report, dict):
                    execution = {**execution, "coverage": coverage_report}
            results.append({"id": f"{run_id}-{digest(str(artifact.relative_to(run_dir)).encode())[:12]}", "run_id": run_id,
                            "created_at": datetime.fromtimestamp(artifact.stat().st_mtime, UTC).isoformat(), "source": "workflow",
                            "proposal_ids": proposal_ids, "result": execution, "artifact": artifact.relative_to(run_dir).as_posix()})
        if not artifacts:
            execution = (run.get("report") or {}).get("execution")
            if isinstance(execution, dict):
                execution = dict(execution)
                coverage_report = (run.get("report") or {}).get("coverage_after_report")
                if isinstance(coverage_report, dict):
                    execution["coverage"] = coverage_report
                tested_names = set(execution.get("generated_passed_tests", [])) | set(execution.get("generated_failed_tests", []))
                proposal_ids = [item["id"] for item in run.get("proposals", []) if item["name"] in tested_names or item["id"] in tested_names]
                results.append({"id": f"{run_id}-workflow", "run_id": run_id, "created_at": run["created_at"], "source": "workflow",
                                "proposal_ids": proposal_ids, "result": execution})
        # Every artifact is one real pytest invocation; expose it once, newest first.
        unique = {item["id"]: item for item in results if item.get("run_id") == run_id}
        return sorted(unique.values(), key=lambda item: item["created_at"], reverse=True)


def _merge_imports(source: str, proposed_imports: list[str]) -> str:
    """Add only missing imports without moving module docstrings/future imports."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise HTTPException(422, f"Merged test module has invalid syntax: {exc.msg}") from exc
    existing = {ast.unparse(node) for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))}
    additions = []
    for statement in proposed_imports:
        try:
            parsed = ast.parse(statement)
        except SyntaxError as exc:
            raise HTTPException(422, f"Invalid generated import: {statement}") from exc
        if len(parsed.body) != 1 or not isinstance(parsed.body[0], (ast.Import, ast.ImportFrom)):
            raise HTTPException(422, f"Only import statements can be merged: {statement}")
        normalized = ast.unparse(parsed.body[0])
        if normalized not in existing:
            additions.append(normalized)
            existing.add(normalized)
    if not additions:
        return source
    lines = source.splitlines()
    insert_after = 0
    for index, node in enumerate(tree.body):
        is_docstring = index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        is_import = isinstance(node, (ast.Import, ast.ImportFrom))
        if is_docstring or is_import:
            insert_after = max(insert_after, node.end_lineno or node.lineno)
        elif insert_after and not is_import:
            break
    insertion = "\n".join(additions) + "\n"
    if insert_after:
        before = "\n".join(lines[:insert_after]).rstrip()
        after = "\n".join(lines[insert_after:]).lstrip()
        return before + "\n" + insertion + ("\n" + after if after else "") + "\n"
    return insertion + "\n" + source

