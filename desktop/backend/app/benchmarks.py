"""Desktop control plane for the existing, file-backed benchmark pipeline.

No benchmark is executed at import/startup. Jobs are explicit subprocesses and
their scientific artifacts remain in the configured experiment output folder.
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException

PILOT7 = {
    "humaneval": ["HumanEval/127", "HumanEval/124", "HumanEval/130"],
    "mbpp": ["16", "453", "117"],
    "swebench": ["django__django-13551"],
}
BENCHMARKS = {
    "humaneval": {"name": "HumanEval", "dataset": "openai/human-eval", "version": "official HumanEval JSONL", "path": "datasets/humaneval/HumanEval.jsonl.gz", "ids": ["HumanEval/127", "HumanEval/124", "HumanEval/130"]},
    "mbpp": {"name": "MBPP", "dataset": "google-research/MBPP sanitized", "version": "official sanitized test split", "path": "datasets/mbpp/sanitized-mbpp.json", "ids": ["16", "453", "117"]},
    "swebench": {"name": "SWE-bench Lite", "dataset": "SWE-bench/SWE-bench_Lite", "version": "official test split", "path": None, "ids": ["django__django-13551"]},
}
TERMINAL = {"completed", "partial_or_failed", "provider_suspended", "interrupted", "cancelled", "launch_error"}


def default_profiles(provider: str, model: str, base_url: str) -> dict[str, dict[str, Any]]:
    limits = {"analyst": (350, 180), "analyst_repair": (250, 180), "generator": (750, 300),
              "generator_repair": (450, 240), "critic": (450, 240), "critic_json_repair": (250, 180)}
    return {role: {"provider": provider, "model": model, "base_url": base_url, "api_key_env": "SMARTTEST_DESKTOP_API_KEY",
                   "api_key_ref": "desktop-default", "temperature": 0, "timeout_seconds": timeout,
                   "max_output_tokens": tokens} for role, (tokens, timeout) in limits.items()}


class BenchmarkService:
    def __init__(self, repo_root: Path, data_dir: Path):
        self.repo_root = repo_root.resolve()
        self.data_dir = data_dir.resolve()
        self.db_path = self.data_dir / "benchmarks.sqlite3"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.processes: dict[str, subprocess.Popen] = {}
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS benchmark_jobs(id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, config TEXT NOT NULL, output_root TEXT NOT NULL, run_dir TEXT NOT NULL, pid INTEGER, error TEXT)")
        self._recover_jobs()

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def _recover_jobs(self):
        # Desktop startup never silently resumes a research run.
        with self.connect() as db:
            rows = db.execute("SELECT id,pid,run_dir FROM benchmark_jobs WHERE status IN ('queued','running')").fetchall()
            for row in rows:
                pid = row["pid"]
                if pid and self._owned_process(pid, row["id"]):
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
                    else:
                        try:
                            os.killpg(int(pid), signal.SIGTERM)
                        except OSError:
                            pass
                db.execute("UPDATE benchmark_jobs SET status='interrupted',updated_at=?,pid=NULL,error=COALESCE(error,'Backend restarted; explicit resume is available from History.') WHERE id=?", (self._now(), row["id"]))
                manifest_path = Path(row["run_dir"]) / "manifest.json"
                manifest = self._json(manifest_path)
                if manifest:
                    manifest.update({"status": "interrupted", "interrupted_at": self._now(), "interruption_source": "Desktop backend restart"})
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _owned_process(pid: int, run_id: str) -> bool:
        """Avoid killing a recycled PID: verify the command identifies this launcher and run."""
        try:
            if os.name == "nt":
                query = f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; if ($p) {{ $p.CommandLine }}"
                result = subprocess.run(["powershell", "-NoProfile", "-Command", query], capture_output=True, text=True, timeout=5)
                command = result.stdout
            else:
                command = Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            return "experiments.benchmark_pipeline" in command and run_id in command
        except (OSError, subprocess.SubprocessError, ValueError):
            return False

    def _output_root(self) -> Path:
        configured = os.getenv("SMARTTEST_BENCHMARK_OUTPUT")
        if configured:
            return Path(configured).expanduser().resolve()
        try:
            if shutil.disk_usage(self.repo_root).free < 5 * 1024**3 and Path("E:/").exists() and shutil.disk_usage("E:/").free > 5 * 1024**3:
                return Path("E:/SmartTest-AI/benchmark-pipeline")
        except OSError:
            pass
        return self.repo_root / "experiments" / "benchmark-pipeline"

    def catalog(self) -> dict[str, Any]:
        entries = []
        for key, spec in BENCHMARKS.items():
            file = self.repo_root / spec["path"] if spec["path"] else None
            ready = bool(file and file.is_file()) if key != "swebench" else None
            instances = list(spec["ids"])
            if ready and key == "humaneval":
                try:
                    with gzip.open(file, "rt", encoding="utf-8") as stream:
                        instances = sorted({str(json.loads(line).get("task_id")) for line in stream if line.strip()})
                except (OSError, json.JSONDecodeError):
                    instances = []
            elif ready and key == "mbpp":
                try:
                    raw = json.loads(file.read_text(encoding="utf-8"))
                    rows = raw.get("data", raw.get("tasks", [])) if isinstance(raw, dict) else raw
                    instances = sorted({str(task["task_id"]) for task in rows if 11 <= int(task.get("task_id", -1)) <= 510 and task.get("code") and task.get("test_list")})
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    instances = []
            entries.append({"id": key, **spec, "known_pilot_instances": spec["ids"], "local_dataset_present": ready,
                            "available_instances": instances if ready is not False else [],
                            "available_instances_count": len(instances) if ready else None,
                            "adapter_dependency_installed": importlib.util.find_spec("datasets") is not None if key == "swebench" else True,
                            "dataset_cache_probe": "not_checked_no_download" if key == "swebench" else "local_file_only",
                            "dataset_size_bytes": file.stat().st_size if file and file.is_file() else None,
                            "readiness": "ready" if ready else "missing_local_dataset" if ready is False else "not_checked_no_download",
                            "score_type": "adapted test-generation protocol; not official benchmark score"})
        runs = self.history()
        return {"benchmarks": entries, "pilot": {"id": "frozen-7", "seed": 42, "selection": PILOT7,
                "protocol": "same selected official instances, reference/direct/multiagent, partial visible suite plus evaluator-only public holdout for HumanEval/MBPP; SWE bug-fixed regression protocol"},
                "output_root": str(self._output_root()), "history": runs}

    def configuration_defaults(self) -> dict[str, Any]:
        config = self._validate_config({})
        config["benchmark"] = "pilot7"
        return config

    def _credential(self) -> str | None:
        try:
            import keyring
            saved = keyring.get_password("SmartTest-AI", "desktop-default")
            if saved:
                return saved
        except Exception:
            pass
        return os.getenv("SMARTTEST_DESKTOP_API_KEY") or os.getenv("OPENAI_API_KEY")

    def _validate_config(self, supplied: dict[str, Any]) -> dict[str, Any]:
        allowed = {"benchmark", "selection", "limit", "seed", "strategies", "suite_profile", "provider", "model", "base_url", "agent_profiles", "iterations", "llm_budget", "generation_tokens", "timeout", "min_quality", "docker_image", "swe_environment", "swe_split", "tool_first"}
        manifest_passthrough = {"selected_ids", "benchmarks", "generation_token_budget", "timeout_seconds", "quality_threshold", "tool_first_enabled", "protocol_version", "dataset_fingerprints", "ollama_runtime"}
        unknown = set(supplied) - allowed - manifest_passthrough
        if unknown:
            raise HTTPException(422, f"Champs inconnus dans la configuration benchmark : {', '.join(sorted(unknown))}")
        c = {"benchmark": "pilot7", "selection": None, "limit": 20, "seed": 42, "strategies": ["reference", "direct", "multiagent"],
             "suite_profile": "partial", "provider": "openai-compatible", "model": "openai/gpt-oss-120b", "base_url": "https://api.groq.com/openai/v1",
             "agent_profiles": {}, "iterations": 2, "llm_budget": 6, "generation_tokens": 750, "timeout": 180,
             "min_quality": 70, "docker_image": "auto", "swe_environment": "official", "swe_split": "test", "tool_first": True}
        c.update(supplied)
        if "benchmarks" in supplied and "benchmark" not in supplied and isinstance(supplied.get("benchmarks"), str):
            c["benchmark"] = supplied["benchmarks"]
        if "selected_ids" in supplied and "selection" not in supplied:
            c["selection"] = supplied["selected_ids"]
        for manifest_key, config_key in (("generation_token_budget", "generation_tokens"), ("timeout_seconds", "timeout"), ("quality_threshold", "min_quality"), ("tool_first_enabled", "tool_first")):
            if manifest_key in supplied and config_key not in supplied:
                c[config_key] = supplied[manifest_key]
        if c["benchmark"] not in {*BENCHMARKS, "all", "pilot7"}:
            raise HTTPException(422, "Unknown benchmark selection")
        if c["provider"] not in {"ollama", "openai-compatible"}:
            raise HTTPException(422, "Unsupported LLM provider")
        if not isinstance(c["model"], str) or not c["model"].strip() or len(c["model"]) > 160:
            raise HTTPException(422, "Model is required")
        if not isinstance(c["base_url"], str) or not c["base_url"].startswith(("http://", "https://")) or any(x in c["base_url"] for x in ("?", "#", "@")):
            raise HTTPException(422, "Base URL must be credential-free HTTP(S)")
        for name, low, high in (("limit", 1, 100), ("iterations", 1, 5), ("llm_budget", 1, 50), ("generation_tokens", 64, 8192), ("timeout", 1, 1800)):
            value = c[name]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise HTTPException(422, f"{name} must be between {low} and {high}")
        if c["suite_profile"] not in {"official", "partial"} or c["swe_environment"] not in {"auto", "official", "project"}:
            raise HTTPException(422, "Invalid benchmark protocol configuration")
        if not isinstance(c["seed"], int) or not isinstance(c["min_quality"], (int, float)) or not 0 <= c["min_quality"] <= 100:
            raise HTTPException(422, "Seed or minimum quality is invalid")
        if not isinstance(c["tool_first"], bool):
            raise HTTPException(422, "tool_first must be a boolean")
        if c["benchmark"] == "pilot7":
            c["benchmark"] = "all"
            c["selection"] = PILOT7
            c["seed"] = 42
            c["suite_profile"] = "partial"
        selection = c.get("selection")
        if selection is not None:
            if isinstance(selection, list) and c["benchmark"] not in {"all", "pilot7"}:
                selection = {c["benchmark"]: selection}
            elif not isinstance(selection, dict):
                raise HTTPException(422, "La sélection doit être une liste d’identifiants ou un objet benchmark → liste d’identifiants officiels.")
            if isinstance(selection, dict):
                if set(selection) - set(BENCHMARKS) or any(not isinstance(ids, list) or len(ids) > 100 or any(isinstance(item, bool) or not isinstance(item, (str, int)) for item in ids) for ids in selection.values()):
                    raise HTTPException(422, "Sélection invalide : chaque benchmark doit contenir une liste d’identifiants officiels (texte ou nombre).")
                if c["benchmark"] not in {"all", "pilot7"}:
                    unexpected = set(selection) - {c["benchmark"]}
                    if unexpected:
                        raise HTTPException(422, f"La sélection contient un autre benchmark que {c['benchmark']}.")
                    selection = {c["benchmark"]: selection.get(c["benchmark"], [])}
                selection = {name: list(dict.fromkeys(str(item).strip() for item in ids if str(item).strip())) for name, ids in selection.items()}
            c["selection"] = selection
        if c["benchmark"] == "all" and not c.get("selection"):
            c["selection"] = {"humaneval": [], "mbpp": [], "swebench": []}
        if c.get("selection") is not None and c["benchmark"] == "all" and not c["selection"]:
            c["selection"] = {"humaneval": [], "mbpp": [], "swebench": []}
        if not isinstance(c["strategies"], list) or not c["strategies"] or not set(c["strategies"]) <= {"reference", "direct", "multiagent"}:
            raise HTTPException(422, "Choose one or more supported strategies")
        if c["docker_image"] != "auto" and (not isinstance(c["docker_image"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}", c["docker_image"])):
            raise HTTPException(422, "Docker image name is invalid")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", c["swe_split"]):
            raise HTTPException(422, "SWE-bench split name is invalid")
        if not isinstance(c["agent_profiles"], dict):
            raise HTTPException(422, "agent_profiles must be an object keyed by agent role")
        profiles = default_profiles(c["provider"], c["model"], c["base_url"])
        profile_fields = {"provider", "model", "base_url", "api_key_env", "api_key_ref", "temperature", "top_p", "reasoning_effort", "timeout_seconds", "num_ctx", "num_thread", "keep_alive", "max_output_tokens", "max_prompt_chars", "source_chars", "task_chars", "tests_chars", "execution_chars", "intelligence_chars", "history_chars", "prompt_suffix"}
        for role, profile in c["agent_profiles"].items():
            if role not in profiles or not isinstance(profile, dict) or set(profile) - profile_fields:
                raise HTTPException(422, f"Invalid agent profile: {role}")
            if len(str(profile.get("prompt_suffix", ""))) > 4000:
                raise HTTPException(422, f"Agent prompt suffix is too long: {role}")
            profiles[role].update(profile)
        for profile in profiles.values():
            profile.update({"api_key_env": "SMARTTEST_DESKTOP_API_KEY", "api_key_ref": "desktop-default"})
            endpoint = urlsplit(str(profile.get("base_url", "")))
            if profile.get("provider") not in {"ollama", "openai-compatible"} or endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise HTTPException(422, "Agent provider or base URL is invalid")
            if not profile.get("model") or not isinstance(profile.get("max_output_tokens"), int) or not 32 <= profile["max_output_tokens"] <= 8192 or not isinstance(profile.get("timeout_seconds"), int) or not 10 <= profile["timeout_seconds"] <= 3600:
                raise HTTPException(422, "Each agent needs a model, 32–8192 output tokens and 10–3600 s timeout")
        c["agent_profiles"] = profiles
        c["strategies"] = [s for s in ("reference", "direct", "multiagent") if s in c["strategies"]]
        if "reference" not in c["strategies"] and not c.get("_resume"):
            # Comparisons may omit reference only when explicitly configured.
            pass
        return c

    def _command(self, c: dict[str, Any], run_id: str, output_root: Path, config_dir: Path) -> list[str]:
        command = [sys.executable, "-m", "experiments.benchmark_pipeline", "--benchmarks", c["benchmark"], "--seed", str(c["seed"]),
                   "--strategies", *c["strategies"], "--model", c["model"], "--suite-profile", c["suite_profile"],
                   "--agent-config", str(config_dir / "agent-profiles.json"), "--docker-image", c["docker_image"],
                   "--swe-environment", c["swe_environment"], "--swe-split", c["swe_split"], "--iterations", str(c["iterations"]),
                   "--llm-budget", str(c["llm_budget"]), "--generation-tokens", str(c["generation_tokens"]), "--timeout", str(c["timeout"]),
                   "--min-quality", str(c["min_quality"]), "--output-dir", str(output_root), "--run-id", run_id]
        if c.get("selection") is not None:
            path = config_dir / "selection.json"
            path.write_text(json.dumps(c["selection"], indent=2), encoding="utf-8")
            command.extend(["--selection-file", str(path)])
        else:
            command.extend(["--limit", str(c["limit"])])
        command.append("--tool-first" if c["tool_first"] else "--no-tool-first")
        return command

    def launch(self, supplied: dict[str, Any], *, resume_id: str | None = None) -> dict[str, Any]:
        c = self._validate_config(supplied)
        with self.connect() as db:
            active_job = db.execute("SELECT id FROM benchmark_jobs WHERE status IN ('queued','running') AND id<>? LIMIT 1", (resume_id or "",)).fetchone()
        if active_job:
            raise HTTPException(409, f"Benchmark {active_job['id']} is already running. Wait for it or cancel it before starting another.")
        uses_llm = any(strategy in c["strategies"] for strategy in ("direct", "multiagent"))
        uses_remote = any(profile["provider"] == "openai-compatible" for profile in c["agent_profiles"].values())
        if uses_llm and uses_remote and not self._credential():
            raise HTTPException(422, "A remote provider is selected but no API key is available in Desktop Settings secure storage.")
        output_root = self._output_root()
        output_root.mkdir(parents=True, exist_ok=True)
        run_id = resume_id or (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_desktop_" + uuid.uuid4().hex[:8])
        config_dir = self.data_dir / "benchmark-configs" / run_id
        config_dir.mkdir(parents=True, exist_ok=True)
        profile_path = config_dir / "agent-profiles.json"
        profile_path.write_text(json.dumps(c["agent_profiles"], ensure_ascii=False, indent=2), encoding="utf-8")
        run_dir = output_root / run_id
        if resume_id:
            with self.connect() as db:
                row = db.execute("SELECT * FROM benchmark_jobs WHERE id=?", (resume_id,)).fetchone()
            if not row or row["status"] not in {"interrupted", "partial_or_failed", "provider_suspended", "launch_error"}:
                raise HTTPException(409, "Seule une expérience interrompue, partielle ou suspendue par quota peut être reprise explicitement.")
            prior = json.loads(row["config"])
            if c != prior:
                raise HTTPException(409, "Resume configuration differs from the persisted benchmark configuration.")
            output_root = Path(row["output_root"]).resolve()
            run_dir = Path(row["run_dir"]).resolve()
            (config_dir / "agent-profiles.json").write_text(json.dumps(c["agent_profiles"], ensure_ascii=False, indent=2), encoding="utf-8")
            if c.get("selection") is not None:
                (config_dir / "selection.json").write_text(json.dumps(c["selection"], indent=2), encoding="utf-8")
            manifest = run_dir / "manifest.json"
            if not manifest.is_file():
                raise HTTPException(409, "The benchmark manifest is missing; this experiment cannot be resumed safely.")
        else:
            if run_dir.exists():
                raise HTTPException(409, "Experiment output directory already exists.")
        env = os.environ.copy()
        env.update({"SMARTTEST_LLM_PROVIDER": c["provider"], "SMARTTEST_LLM_BASE_URL": c["base_url"], "OLLAMA_MODEL": c["model"],
                    "SMARTTEST_LLM_RATE_LIMIT_RETRIES": "2", "SMARTTEST_LLM_NETWORK_RETRIES": "1", "SMARTTEST_LLM_MAX_RETRY_WAIT_SECONDS": "20"})
        try:
            llm_settings = json.loads((self.data_dir / "llm-settings.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            llm_settings = {}
        for setting, environment in (("rpm_limit", "SMARTTEST_LLM_RPM_LIMIT"), ("tpm_limit", "SMARTTEST_LLM_TPM_LIMIT")):
            if llm_settings.get(setting) is not None:
                env[environment] = str(llm_settings[setting])
        secret = self._credential()
        if secret:
            env["SMARTTEST_DESKTOP_API_KEY"] = secret
        command = self._command(c, run_id, output_root, config_dir)
        log_path = config_dir / "launcher.log"
        log_file = log_path.open("a", encoding="utf-8")
        try:
            process = subprocess.Popen(command, cwd=self.repo_root, env=env, stdout=log_file, stderr=subprocess.STDOUT,
                                       text=True, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), start_new_session=(os.name != "nt"))
        except OSError as error:
            log_file.close()
            raise HTTPException(503, f"Benchmark launcher could not start: {error}") from error
        self.processes[run_id] = process
        with self.connect() as db:
            db.execute("INSERT INTO benchmark_jobs(id,status,created_at,updated_at,config,output_root,run_dir,pid,error) VALUES(?,?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET status=excluded.status,updated_at=excluded.updated_at,pid=excluded.pid,error=NULL",
                       (run_id, "running", self._now(), self._now(), json.dumps(c), str(output_root), str(run_dir), process.pid))
        threading.Thread(target=self._watch, args=(run_id, process, log_file), daemon=True).start()
        return {"id": run_id, "status": "running", "run_dir": str(run_dir), "message": "Benchmark launcher started; no LLM or Docker work is executed by the API request."}

    def _watch(self, run_id: str, process: subprocess.Popen, log_file):
        code = process.wait()
        log_file.close()
        manifest_path = self._run_dir(run_id) / "manifest.json"
        manifest = self._json(manifest_path) or {}
        status = manifest.get("status") or ("completed" if code == 0 else "partial_or_failed")
        if status not in TERMINAL - {"cancelled", "launch_error"}:
            status = "completed" if code == 0 else "partial_or_failed"
        with self.connect() as db:
            db.execute("UPDATE benchmark_jobs SET status=?,updated_at=?,pid=NULL,error=? WHERE id=?", (status, self._now(), None if code == 0 else f"Launcher exit code {code}", run_id))
        self.processes.pop(run_id, None)

    def _run_dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", run_id):
            raise HTTPException(404, "Benchmark experiment not found")
        with self.connect() as db:
            row = db.execute("SELECT run_dir,output_root FROM benchmark_jobs WHERE id=?", (run_id,)).fetchone()
        if row:
            root = Path(row["run_dir"]).resolve()
            output_root = Path(row["output_root"]).resolve()
            if root.parent != output_root or root.name != run_id:
                raise HTTPException(404, "Benchmark experiment not found")
        else:
            candidate = next((folder / run_id for folder in self._history_roots() if (folder / run_id / "manifest.json").is_file()), None)
            if candidate is None:
                raise HTTPException(404, "Benchmark experiment not found")
            root = candidate.resolve()
            if root.parent not in self._history_roots():
                raise HTTPException(404, "Benchmark experiment not found")
        return root

    @staticmethod
    def _json(path: Path, default=None):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default

    def _log(self, run_id: str) -> str:
        path = self.data_dir / "benchmark-configs" / run_id / "launcher.log"
        return path.read_text(encoding="utf-8", errors="replace")[-30000:] if path.is_file() else ""

    def history(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT id,status,created_at,updated_at,run_dir,error FROM benchmark_jobs ORDER BY created_at DESC").fetchall()
        found = {row["id"]: dict(row) | {"manifest": self._json(Path(row["run_dir"]) / "manifest.json", {})} for row in rows}
        for root in self._history_roots():
            if not root.is_dir():
                continue
            for folder in root.iterdir():
                manifest = self._json(folder / "manifest.json") if folder.is_dir() else None
                if manifest and manifest.get("run_id") and folder.name not in found:
                    found[folder.name] = {"id": folder.name, "status": manifest.get("status", "unknown"), "created_at": manifest.get("created_at"),
                                          "updated_at": manifest.get("finished_at"), "run_dir": str(folder), "error": None, "manifest": manifest, "external_history": True}
        return sorted(found.values(), key=lambda item: str(item.get("created_at") or ""), reverse=True)

    def _history_roots(self) -> list[Path]:
        candidates = [self._output_root(), self.repo_root / "experiments" / "benchmark-pipeline", Path("E:/SmartTest-AI/benchmark-pipeline")]
        roots: list[Path] = []
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                if resolved not in roots:
                    roots.append(resolved)
            except OSError:
                continue
        return roots

    def active(self) -> list[str]:
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT id FROM benchmark_jobs WHERE status IN ('queued','running')")]

    def cancel_active_runs(self) -> list[str]:
        cancelled = []
        for run_id in self.active():
            try:
                self.cancel(run_id)
                cancelled.append(run_id)
            except HTTPException:
                continue
        return cancelled

    def get(self, run_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT * FROM benchmark_jobs WHERE id=?", (run_id,)).fetchone()
        run_dir = self._run_dir(run_id)
        data = dict(row) if row else {"id": run_id, "status": "historical", "run_dir": str(run_dir), "config": "{}", "error": None, "pid": None}
        manifest = self._json(run_dir / "manifest.json", {}) or {}
        if not row:
            selected = manifest.get("selected_ids") or {}
            stored = manifest.get("configuration") or manifest.get("config")
            data["config"] = dict(stored) if isinstance(stored, dict) else {key: manifest[key] for key in ("benchmark", "strategies", "model", "provider", "base_url", "suite_profile", "seed", "iterations", "llm_budget", "generation_tokens", "timeout_seconds", "timeout", "quality_threshold", "min_quality", "agent_profiles", "tool_first", "tool_first_enabled", "swe_environment", "swe_split", "docker_image") if key in manifest}
            if "timeout_seconds" in data["config"] and "timeout" not in data["config"]:
                data["config"]["timeout"] = data["config"]["timeout_seconds"]
            if "quality_threshold" in data["config"] and "min_quality" not in data["config"]:
                data["config"]["min_quality"] = data["config"]["quality_threshold"]
            if "tool_first_enabled" in data["config"] and "tool_first" not in data["config"]:
                data["config"]["tool_first"] = data["config"]["tool_first_enabled"]
            data["config"].setdefault("selection", selected)
            data["config"].setdefault("benchmark", "all" if len(selected) > 1 else next(iter(selected), "unknown"))
        result = self._json(run_dir / "benchmark_results.json", {}) or {}
        instances = []
        for benchmark, ids in (manifest.get("selected_ids") or {}).items():
            for task_id in ids:
                safe = str(task_id).replace("/", "_").replace("\\", "_")
                task_file = run_dir / benchmark / safe / "task_results.json"
                task = self._json(task_file, {}) or {"benchmark": benchmark, "task_id": task_id, "strategies": {}}
                task["strategies"] = {
                    strategy: self._hydrate_strategy(run_dir, benchmark, task_id, strategy, record)
                    for strategy, record in (task.get("strategies") or {}).items()
                }
                split = task.get("reference_suite_split") or {}
                for strategy, record in task["strategies"].items():
                    counts = dict(record.get("suite_counts") or {})
                    counts.setdefault("visible_reference_checks", split.get("initial_checks"))
                    counts.setdefault("holdout_checks", split.get("holdout_checks"))
                    tests = record.get("generated_tests")
                    if isinstance(tests, str):
                        counts["generated_test_functions"] = len(re.findall(r"^\s*(?:async\s+)?def\s+test_", tests, re.MULTILINE))
                        record["tests_generated"] = counts["generated_test_functions"]
                    execution = record.get("execution") or {}
                    generated_cases = [case for case in execution.get("test_cases", []) if case.get("generated")]
                    if generated_cases:
                        counts["generated_cases_collected"] = len(generated_cases)
                    counts.setdefault("collected_total", execution.get("collected") if isinstance(execution, dict) else None)
                    record["suite_counts"] = counts
                    safe_task = str(task_id).replace("/", "_").replace("\\", "_")
                    holdout_path = run_dir / benchmark / safe_task / "evaluator_holdout" / strategy / "pytest" / "logs" / "execution-result.json"
                    holdout_result = self._json(holdout_path, {}) or {}
                    cases = [case for case in holdout_result.get("test_cases", []) if not case.get("generated")]
                    if cases:
                        if record.get("evaluator_holdout"):
                            record["legacy_evaluator_holdout"] = record["evaluator_holdout"]
                        passed = sum(case.get("status") == "passed" for case in cases)
                        record["evaluator_holdout"] = {"passed": passed == len(cases), "checks_passed": passed,
                                                       "checks_total": len(cases), "candidate_suite_exit_code": holdout_result.get("exit_code"),
                                                       "criterion": "official holdout test cases only; generated-case failures reported separately"}
                instances.append(task)
        progress = sum(len(i.get("strategies", {})) for i in instances)
        planned = sum(len((manifest.get("selected_ids") or {}).get(name, [])) for name in ("humaneval", "mbpp", "swebench")) * len(manifest.get("strategies", []))
        launcher_log = self._log(run_id)
        terminal_status = str((row["status"] if row else manifest.get("status")) or "").lower()
        if terminal_status not in {"queued", "running", "pending"}:
            suspension = manifest.get("provider_suspension") if terminal_status == "provider_suspended" else None
            if suspension:
                wait = suspension.get("retry_after_seconds")
                delay = f"Délai fournisseur annoncé : {float(wait):.0f} s." if isinstance(wait, (int, float)) else "Délai de reprise non communiqué."
                current_activity = f"Suspendue · quota fournisseur {suspension.get('kind', 'TPD')} épuisé · {delay} Reprise explicite disponible dans l’historique."
            else:
                current_activity = f"Expérience finalisée · état opérationnel : {terminal_status or 'historique'}"
        else:
            current_activity = next((line for line in reversed(launcher_log.splitlines()) if line.strip()), "")
        data.update({"config": json.loads(row["config"]) if row else data["config"], "manifest": manifest, "result": result, "instances": instances,
                     "launcher_log": launcher_log, "current_activity": current_activity,
                     "progress": {"done": progress, "total": planned, "percent": round(progress * 100 / planned, 1) if planned else 0},
                     "events": self._events(run_dir), "artifacts": self._artifacts(run_dir),
                     "candidate_reviews": self._candidate_reviews(run_dir)})
        return data

    @staticmethod
    def _candidate_reviews(run_dir: Path) -> list[dict[str, Any]]:
        folder = run_dir / "candidate-reviews"
        if not folder.is_dir():
            return []
        return [value for path in sorted(folder.glob("*/review.json"))
                if (value := BenchmarkService._json(path, {}))]

    def reevaluate_candidate(self, run_id: str, benchmark: str, task_id: str, strategy: str) -> dict[str, Any]:
        """Evaluate an archived executed candidate with the common Critic only; no Docker run."""
        if benchmark not in {"humaneval", "mbpp"} or strategy not in {"direct", "multiagent"}:
            raise HTTPException(422, "Réévaluation archivée disponible pour HumanEval/MBPP et les stratégies direct/multi-agent.")
        run_dir = self._run_dir(run_id)
        manifest = self._json(run_dir / "manifest.json", {}) or {}
        safe = task_id.replace("/", "_")
        task = self._json(run_dir / benchmark / safe / "task_results.json", {}) or {}
        record = (task.get("strategies") or {}).get(strategy)
        if not record:
            raise HTTPException(404, "Candidat archivé introuvable pour cette instance et cette stratégie.")
        hydrated = self._hydrate_strategy(run_dir, benchmark, task_id, strategy, record)
        generated = hydrated.get("best_generated_tests") or hydrated.get("generated_tests") or ""
        execution = hydrated.get("execution") or {}
        if not generated.strip() or not isinstance(execution, dict) or execution.get("exit_code") is None:
            raise HTTPException(409, "Le candidat archivé doit avoir un code généré et une preuve Pytest persistée.")
        candidates = [run_dir / benchmark / safe / strategy / "graph" / "project",
                      run_dir / benchmark / safe / strategy / "project",
                      run_dir / benchmark / safe / "reference" / "project"]
        project = next((path for path in candidates if path.is_dir()), None)
        source_path = project / "solution.py" if project else None
        if source_path is None or not source_path.is_file():
            raise HTTPException(409, "Snapshot source archivé absent; aucun dataset ne sera téléchargé pour compléter la réévaluation.")
        source = source_path.read_text(encoding="utf-8", errors="replace")[:20_000]
        reference_path = project / "tests" / "test_reference.py" if project else None
        reference = reference_path.read_text(encoding="utf-8", errors="replace")[:8_000] if reference_path and reference_path.is_file() else ""
        baseline = self._json(run_dir / benchmark / safe / "reference" / "pytest" / "logs" / "execution-result.json", {}) or {}
        graph_root = run_dir / benchmark / safe / strategy / "graph"
        graph_report = self._json(graph_root / "report.json", {}) or {}
        best_iteration = max(0, int((graph_report.get("coverage_goal") or {}).get("best_iteration") or 1) - 1)
        mutation = self._json(graph_root / f"iteration-{best_iteration}" / "mutation" / "mutation_results.json", {}) or {}
        config = manifest.get("configuration") or manifest.get("config") or {}
        review_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        review_dir = run_dir / "candidate-reviews" / review_id
        try:
            if str(self.repo_root) not in sys.path:
                sys.path.insert(0, str(self.repo_root))
            from experiments.benchmark_pipeline import _common_critic
            assessment = _common_critic(benchmark, {"task_id": task_id, "prompt": source}, generated, execution,
                                        mutation, baseline, source, reference, review_dir,
                                        float(config.get("min_quality", config.get("quality_threshold", 70))),
                                        agent_profiles=config.get("agent_profiles") or {})
        except Exception as error:  # archive a failed review without changing the historical result
            assessment = {"status": "uncertain", "assessment_status": "unavailable", "accepted": False,
                          "error": f"{type(error).__name__}: {error}"[:1500]}
        result = {"review_id": review_id, "benchmark": benchmark, "task_id": task_id, "strategy": strategy,
                  "candidate_source": "archived best executed candidate", "source_artifact": source_path.relative_to(run_dir).as_posix(),
                  "execution_reused": True, "docker_executed": False, "created_at": self._now(), "assessment": assessment}
        review_dir.mkdir(parents=True, exist_ok=True)
        (review_dir / "review.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        event = {"timestamp": result["created_at"], "event_class": "candidate_review", "event": "archived_candidate_reevaluated",
                 "review_id": review_id, "benchmark": benchmark, "instance": task_id, "strategy": strategy,
                 "status": assessment.get("status"), "docker_executed": False}
        with (run_dir / "candidate-reviews" / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        return result

    @staticmethod
    def _artifacts(run_dir: Path) -> list[str]:
        if not run_dir.is_dir():
            return []
        return [path.relative_to(run_dir).as_posix() for path in sorted(run_dir.rglob("*")) if path.is_file() and not any(part in {".git", ".venv", "swe-oracle"} for part in path.parts)][:2000]

    def _hydrate_strategy(self, run_dir: Path, benchmark: str, task_id: str, strategy: str, record: dict[str, Any]) -> dict[str, Any]:
        """Attach real saved code, pytest logs and per-iteration evidence to old records."""
        safe = str(task_id).replace("/", "_").replace("\\", "_")
        root = run_dir / benchmark / safe / strategy
        if strategy == "multiagent":
            root /= "graph"
        hydrated = dict(record)
        hydrated["workflow_status"] = record.get("operational_status") or record.get("status")
        common = root / "common-evaluator" / "evaluation.json"
        if not hydrated.get("common_evaluation") and common.is_file():
            hydrated["common_evaluation"] = {"status": hydrated.get("quality_status"), "critic": self._json(common, {}) or {}}
        iterations = self._json(root / "iteration_history.json", []) or []
        hydrated.setdefault("iteration_history", iterations)
        if strategy == "multiagent":
            generated_path = root / "generated_tests" / "test_generated_final.py"
            if not generated_path.is_file():
                generated_path = root / "generated_tests" / "test_generated_best.py"
            logs = root / f"iteration-{max(0, len(iterations) - 1)}" / "logs" / "pytest-docker.txt"
            if not logs.is_file():
                logs = root / "iteration-0" / "logs" / "pytest-docker.txt"
            hydrated.setdefault("internal_critic", self._json(root / "report.json", {}).get("critic") if (root / "report.json").is_file() else None)
            execution_paths = sorted((root / "iteration-0").parent.glob("iteration-*/logs/execution-result.json"),
                                     key=lambda path: int(re.search(r"iteration-(\d+)", str(path)).group(1)))
            if execution_paths:
                execution_path = execution_paths[-1]
                logs = execution_path.parent / "pytest-docker.txt"
                candidate_durations = []
                for path in execution_paths:
                    value = self._json(path, {}) or {}
                    duration = value.get("duration_seconds")
                    if isinstance(duration, (int, float)) and duration >= 0:
                        candidate_durations.append(float(duration))
                baseline_execution = self._json(root / "baseline" / "logs" / "execution-result.json", {}) or {}
                baseline_duration = baseline_execution.get("duration_seconds")
                if isinstance(baseline_duration, (int, float)) and baseline_duration >= 0:
                    candidate_durations.append(float(baseline_duration))
                if candidate_durations:
                    # Recompute the view from persisted Pytest artifacts without
                    # editing the archived task result; mutant runs are reported separately.
                    hydrated["docker_duration_seconds"] = round(sum(candidate_durations), 3)
            else:
                execution_path = root / "baseline" / "logs" / "execution-result.json"
        else:
            generated_candidates = sorted((root / "pytest-generated" / "runtime" / "app" / "tests" / "smarttest_generated").glob("*.py")) if (root / "pytest-generated" / "runtime" / "app" / "tests" / "smarttest_generated").is_dir() else []
            generated_path = generated_candidates[-1] if generated_candidates else root / "generated_tests.py"
            logs = root / "pytest-generated" / "logs" / "pytest-docker.txt"
            execution_path = root / "pytest-generated" / "logs" / "execution-result.json"
            if strategy == "reference":
                logs = root / "pytest" / "logs" / "pytest-docker.txt"
                execution_path = root / "pytest" / "logs" / "execution-result.json"
        if not isinstance(hydrated.get("execution"), dict) or not (hydrated.get("execution") or {}).get("coverage"):
            saved_execution = self._json(execution_path, {}) or {}
            if saved_execution:
                hydrated["execution"] = saved_execution
        totals = ((hydrated.get("execution") or {}).get("coverage") or {}).get("totals") or {}
        statement_percent = totals.get("percent_statements_covered")
        if statement_percent is None:
            covered, count = totals.get("covered_lines"), totals.get("num_statements")
            statement_percent = round(100 * covered / count, 2) if isinstance(covered, (int, float)) and isinstance(count, (int, float)) and count else None
        if statement_percent is not None:
            if "line_coverage" in hydrated:
                hydrated.setdefault("legacy_reported_line_coverage", hydrated["line_coverage"])
            hydrated["line_coverage"] = statement_percent
            hydrated["combined_coverage"] = totals.get("percent_covered")
            hydrated["metric_version"] = "2.0"
        if totals.get("percent_branches_covered") is not None:
            hydrated["branch_coverage"] = totals["percent_branches_covered"]
        if hydrated.get("docker_duration_seconds") is None and (hydrated.get("execution") or {}).get("duration_seconds") is not None:
            hydrated["docker_duration_seconds"] = hydrated["execution"]["duration_seconds"]
        call_files = list(root.rglob("llm_calls.json")) if root.is_dir() else []
        call_rows = [call for path in call_files for call in (self._json(path, {}) or {}).get("calls", [])]
        incomplete_calls = [call for call in call_rows if call.get("outcome") == "failed" and (call.get("prompt_tokens") is None or call.get("output_tokens") is None)]
        hydrated["llm_usage_missing_calls"] = len(incomplete_calls)
        if incomplete_calls:
            hydrated["llm_tokens_complete"] = False
        elif isinstance(hydrated.get("tokens"), dict) and isinstance(hydrated["tokens"].get("prompt"), (int, float)) and isinstance(hydrated["tokens"].get("output"), (int, float)):
            hydrated.setdefault("llm_tokens_complete", True)
        if strategy == "direct" and hydrated.get("status") == "error" and "syntax" in str(hydrated.get("error", "")).lower() and not hydrated.get("llm_calls"):
            hydrated["legacy_reported_llm_calls"] = hydrated.get("llm_calls", 0)
            hydrated["llm_calls"] = 1
            hydrated["generation_llm_calls"] = 1
            hydrated["pipeline_llm_calls"] = 1
            hydrated["llm_call_count_basis"] = "one-shot response is implied by persisted generated-code syntax error; token usage was not saved"
            hydrated["llm_tokens_complete"] = False
        if not hydrated.get("generated_tests") and generated_path.is_file():
            hydrated["generated_tests"] = generated_path.read_text(encoding="utf-8", errors="replace")[:100_000]
        if strategy == "multiagent":
            iteration_files = sorted((root / "generated_tests").glob("test_generated_iteration-*.py"),
                                     key=lambda path: int(re.search(r"iteration-(\d+)", path.name).group(1)))
            if iteration_files:
                latest_path = iteration_files[-1]
                hydrated["latest_generated_tests"] = latest_path.read_text(encoding="utf-8", errors="replace")[:100_000]
                hydrated["latest_candidate_iteration"] = int(re.search(r"iteration-(\d+)", latest_path.name).group(1))
            if generated_path.is_file():
                hydrated["best_generated_tests"] = hydrated.get("generated_tests") or generated_path.read_text(encoding="utf-8", errors="replace")[:100_000]
        else:
            hydrated["best_generated_tests"] = hydrated.get("generated_tests")
            hydrated["latest_generated_tests"] = hydrated.get("generated_tests")
        best_tests = hydrated.get("best_generated_tests") or hydrated.get("generated_tests") or ""
        if isinstance(best_tests, str):
            hydrated["tests_generated"] = len(re.findall(r"^\s*(?:async\s+)?def\s+test_", best_tests, re.MULTILINE))
        internal = hydrated.get("internal_critic") or hydrated.get("critic") or {}
        common_eval = hydrated.get("common_evaluation") or {}
        common_critic = common_eval.get("critic") or {}
        hydrated["internal_verdict"] = (
            "accepted" if internal.get("assessment_status") == "evaluated" and internal.get("accepted") is True else
            "not_accepted" if internal.get("assessment_status") == "evaluated" else
            "uncertain" if internal.get("assessment_status") == "uncertain" else "not_evaluated"
        )
        hydrated["common_verdict"] = common_eval.get("status") or "not_evaluated"
        hydrated["candidate_quality_status"] = hydrated["common_verdict"]

        def coverage_snapshot(value: dict[str, Any] | None) -> dict[str, Any]:
            totals = (((value or {}).get("coverage") or {}).get("totals") or {})
            line = totals.get("percent_statements_covered")
            if line is None and totals.get("num_statements"):
                line = round(100 * totals.get("covered_lines", 0) / totals["num_statements"], 2)
            return {"line": line, "branch": totals.get("percent_branches_covered"), "combined": totals.get("percent_covered")}

        baseline_path = run_dir / benchmark / safe / "reference" / "pytest" / "logs" / "execution-result.json"
        if not baseline_path.is_file():
            baseline_path = root / "baseline" / "logs" / "execution-result.json"
        baseline_execution = self._json(baseline_path, {}) or {}
        hydrated["coverage_baseline"] = coverage_snapshot(baseline_execution)
        last_candidate_execution = self._json(execution_path, {}) or {}
        hydrated["coverage_last_candidate"] = coverage_snapshot(last_candidate_execution)
        hydrated["coverage_best_candidate"] = coverage_snapshot(hydrated.get("execution"))
        if hydrated["coverage_best_candidate"].get("line") is not None:
            hydrated["line_coverage"] = hydrated["coverage_best_candidate"]["line"]
            hydrated["branch_coverage"] = hydrated["coverage_best_candidate"].get("branch")
            hydrated["combined_coverage"] = hydrated["coverage_best_candidate"].get("combined")
        if logs.is_file():
            hydrated["execution_log"] = logs.read_text(encoding="utf-8", errors="replace")[-50_000:]
        return hydrated

    def _events(self, run_dir: Path) -> list[dict[str, Any]]:
        events = []
        for path in sorted(run_dir.rglob("events.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                event["artifact"] = path.relative_to(run_dir).as_posix()
                original_node = str(event.get("node", "")).lower()
                event["source_node"] = original_node
                event["node"] = "executor" if original_node == "validation" else original_node
                if event.get("event_class") != "candidate_review":
                    event["event_class"] = "agent" if event["node"] in {"analyst", "generator", "executor", "critic"} else "technical"
                parts = path.relative_to(run_dir).parts
                if len(parts) >= 3 and parts[0] in BENCHMARKS:
                    event.setdefault("benchmark", parts[0])
                    event.setdefault("instance", parts[1].replace("_", "/", 1) if parts[0] == "humaneval" else parts[1])
                    event.setdefault("strategy", parts[2])
                events.append(event)
        for path in sorted(run_dir.rglob("llm_calls.json")):
            data = self._json(path, {}) or {}
            rel = path.relative_to(run_dir).as_posix()
            parts = Path(rel).parts
            is_common = "common-evaluator" in parts
            strategy = "multiagent" if "multiagent" in parts else "direct" if "direct" in parts else "reference"
            for call_index, call in enumerate(data.get("calls", [])):
                agent = str(call.get("agent", "")).lower()
                if is_common:
                    event_class, node = "technical", "common_evaluator"
                elif agent in {"analyst", "generator", "critic"}:
                    event_class, node = "agent", agent
                else:
                    continue
                events.append({"event_class": event_class, "event": "llm_call", "node": node,
                               "status": call.get("outcome"), "timestamp": call.get("timestamp"),
                               "iteration": call.get("iteration"), "duration_seconds": call.get("duration_seconds"),
                               "llm_calls": 1, "prompt_tokens": call.get("prompt_tokens"),
                               "output_tokens": call.get("output_tokens"),
                               "prompt_chars": call.get("prompt_chars"), "response_chars": call.get("response_chars"),
                               "provider": call.get("provider"), "model": call.get("model"),
                               "finish_reason": call.get("finish_reason"),
                               "provider_attempts": call.get("provider_attempts") if call.get("provider_attempts") is not None else (1 + int(call.get("provider_retries") or 0) if call.get("outcome") in {"completed", "failed"} or int(call.get("provider_retries") or 0) else 0),
                               "provider_retries": call.get("provider_retries"),
                               "provider_retry_wait_seconds": call.get("provider_retry_wait_seconds"),
                               "quota_waits": call.get("provider_quota_waits"),
                               "quota_wait_seconds": call.get("provider_quota_wait_seconds"),
                               "requested_output_tokens": call.get("requested_output_tokens", call.get("max_output_tokens")),
                               "effective_output_tokens": call.get("effective_output_tokens"),
                               "tokens": ((call.get("prompt_tokens") or 0) + (call.get("output_tokens") or 0)) if call.get("prompt_tokens") is not None or call.get("output_tokens") is not None else None,
                               "error": call.get("error_detail"), "artifact": rel, "call_index": call_index,
                               "benchmark": parts[0] if len(parts) > 2 else None,
                               "instance": parts[1] if len(parts) > 2 else None,
                               "strategy": strategy, "provider_retry_kinds": call.get("provider_retry_kinds")})
        for path in sorted(run_dir.rglob("task_results.json")):
            task = self._json(path, {}) or {}
            for strategy, record in (task.get("strategies") or {}).items():
                events.append({"event_class": "summary", "instance": task.get("task_id"), "benchmark": task.get("benchmark"), "strategy": strategy,
                               "status": record.get("status"), "duration_seconds": record.get("duration_seconds"),
                               "provider": record.get("provider"), "model": record.get("model"),
                               "llm_calls": record.get("llm_calls"), "tokens": record.get("tokens"),
                               "autonomous_repair_successes": record.get("autonomous_repair_successes"), "autonomous_repair_attempts": record.get("autonomous_repair_attempts"),
                               "provider_retries": record.get("provider_retries"), "provider_retry_wait_seconds": record.get("provider_retry_wait_seconds"),
                               "error_phase": record.get("error_phase"), "error": record.get("error"), "updated_from": path.relative_to(run_dir).as_posix()})
        unique = {}
        for index, event in enumerate(events):
            key = (event.get("artifact"), event.get("timestamp"), event.get("call_index"), event.get("node"), event.get("event"), event.get("status"), event.get("strategy"), event.get("instance"), event.get("updated_from"))
            unique.setdefault(key, (index, event))
        ordered = [item[1] for item in sorted(unique.values(), key=lambda pair: (pair[1].get("timestamp") is None, str(pair[1].get("timestamp") or ""), pair[0]))]
        return ordered

    def cancel(self, run_id: str) -> dict[str, Any]:
        process = self.processes.get(run_id)
        if process is None or process.poll() is not None:
            raise HTTPException(409, "This experiment is not running in the current Desktop session.")
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
        run_dir = self._run_dir(run_id)
        manifest_path = run_dir / "manifest.json"
        manifest = self._json(manifest_path, {})
        if manifest:
            manifest.update({"status": "interrupted", "interrupted_at": self._now(), "interruption_source": "Desktop user cancellation"})
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.connect() as db:
            db.execute("UPDATE benchmark_jobs SET status='interrupted',updated_at=?,pid=NULL,error='Cancelled from Desktop; resume is explicit.' WHERE id=?", (self._now(), run_id))
        self.processes.pop(run_id, None)
        return self.get(run_id)

    def artifact(self, run_id: str, relative: str) -> tuple[Path, bytes]:
        root = self._run_dir(run_id)
        target = (root / relative).resolve()
        if target != root and root not in target.parents or not target.is_file() or target.stat().st_size > 20 * 1024 * 1024:
            raise HTTPException(404, "Artifact not found or exceeds 20 MB")
        if "swe-oracle" in target.parts:
            raise HTTPException(404, "SWE-bench gold worktrees are not exposed as benchmark artifacts")
        return target, target.read_bytes()

    def export(self, run_id: str, fmt: str) -> tuple[str, bytes, str]:
        run = self.get(run_id)
        tasks = run["result"].get("tasks") or run["instances"]
        rows = []
        for task in tasks:
            for strategy, record in (task.get("strategies") or {}).items():
                rows.append({"benchmark": task.get("benchmark"), "task_id": task.get("task_id"), "strategy": strategy,
                             "status": record.get("status"), "quality_status": record.get("quality_status"),
                             "line_coverage": record.get("line_coverage"), "branch_coverage": record.get("branch_coverage"),
                             "mutation_score": (record.get("mutation") or {}).get("incremental_mutation_score", (record.get("mutation") or {}).get("mutation_score")),
                             "llm_calls": record.get("llm_calls"), "provider_retries": record.get("provider_retries"),
                             "provider_retry_wait_seconds": record.get("provider_retry_wait_seconds"),
                             "duration_seconds": record.get("duration_seconds"), "error": record.get("error")})
        if fmt == "json":
            content = json.dumps(run["result"] or {"manifest": run["manifest"], "instances": tasks}, ensure_ascii=False, indent=2).encode()
            return f"{run_id}.json", content, "application/json"
        if fmt == "csv":
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=list(rows[0]) if rows else ["benchmark", "task_id", "strategy", "status"])
            writer.writeheader(); writer.writerows(rows)
            return f"{run_id}.csv", buffer.getvalue().encode(), "text/csv; charset=utf-8"
        if fmt == "md":
            lines = [f"# Benchmark experiment {run_id}", "", "Adapted test-generation protocol. Not an official benchmark score.", "", "| Benchmark / ID | Strategy | Status | Quality | Line coverage | Branch coverage | Mutation | LLM calls | Duration (s) |", "|---|---|---|---|---:|---:|---:|---:|---:|"]
            lines += [f"| {r['benchmark']} / {r['task_id']} | {r['strategy']} | {r['status']} | {r['quality_status']} | {r['line_coverage']} | {r['branch_coverage']} | {r['mutation_score']} | {r['llm_calls']} | {r['duration_seconds']} |" for r in rows]
            return f"{run_id}.md", ("\n".join(lines) + "\n").encode(), "text/markdown; charset=utf-8"
        if fmt == "zip":
            buffer = io.BytesIO()
            root = Path(run["run_dir"])
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name in run["artifacts"]:
                    path = (root / name).resolve()
                    if path.is_file() and root in path.parents and path.stat().st_size <= 20 * 1024 * 1024:
                        archive.write(path, name)
            return f"{run_id}.zip", buffer.getvalue(), "application/zip"
        raise HTTPException(422, "Export format must be json, csv, md or zip")
