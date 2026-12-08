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
from typing import Any

from fastapi import HTTPException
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
            """)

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
        self.processes: dict[str, subprocess.Popen] = {}
        self.lock = threading.RLock()
        self.allowed_roots = [self.repo_root, Path.home(), self.data_dir]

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
        run_id = uuid.uuid4().hex[:16]
        with self.store.connect() as db:
            db.execute("INSERT INTO runs(id,project,status,created_at) VALUES(?,?,?,?)", (run_id, str(project), "queued", now()))
        thread = threading.Thread(target=self._run_pipeline, args=(run_id, project, payload), daemon=True)
        thread.start()
        return run_id

    def _run_pipeline(self, run_id: str, project: Path, payload: dict[str, Any]):
        args = [sys.executable, str(self.repo_root / "platform_cli.py"), "run", str(project), "--iterations", str(max(1, min(5, int(payload.get("iterations", 2))))),
                "--repair-attempts", str(max(0, min(5, int(payload.get("repair_attempts", 2))))), "--timeout", str(max(1, int(payload.get("timeout", 180)))),
                "--llm-timeout", str(max(10, int(payload.get("llm_timeout", 600)))), "--workflow-timeout", str(max(60, int(payload.get("workflow_timeout", 7200)))), "--run-id", run_id]
        if payload.get("model"):
            args.extend(["--model", str(payload["model"])])
        if payload.get("mutation_testing"):
            args.extend(["--mutation-testing", "--max-mutants", str(max(1, min(100, int(payload.get("max_mutants", 20)))))])
        kwargs: dict[str, Any] = {"cwd": self.repo_root, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
                                  "text": True, "encoding": "utf-8", "errors": "replace", "bufsize": 1}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(args, **kwargs)
            with self.lock:
                self.processes[run_id] = proc
            with self.store.connect() as db:
                db.execute("UPDATE runs SET status=? WHERE id=?", ("running", run_id))
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", project.name).strip("._")[:60] or "project"
            run_dir = self.repo_root / "experiments" / "projects" / safe_name / run_id
            with self.store.connect() as db:
                db.execute("UPDATE runs SET run_dir=? WHERE id=?", (str(run_dir), run_id))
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
                status = "cancelled" if cancelled else "completed" if code == 0 else "failed"
                db.execute("UPDATE runs SET status=?,error=? WHERE id=?", (status, None if status != "failed" else f"CLI exited with code {code}", run_id))
            if run_dir.is_dir() and status != "cancelled":
                self._load_proposals(run_id, project, run_dir)
            self.store.audit(run_id, "pipeline_finished", {"exit_code": code, "status": status})
        except Exception as exc:
            with self.store.connect() as db:
                db.execute("UPDATE runs SET status='failed',error=? WHERE id=?", (str(exc), run_id))
            self.store.audit(run_id, "pipeline_error", {"error": str(exc)})
        finally:
            with self.lock:
                self.processes.pop(run_id, None)

    def _load_proposals(self, run_id: str, project: Path, run_dir: Path):
        candidates = [run_dir / "generated_tests" / "test_generated_best.py", run_dir / "generated_tests" / "test_generated_final.py"]
        candidate = next((path for path in candidates if path.is_file()), None)
        if not candidate:
            report = self.read_json(run_dir / "report.json", {})
            candidate = Path(report.get("final_test_suite") or "")
        if not candidate or not candidate.is_file():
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
                         "proposed_code": item["code"], "origin": "SmartTest-AI agents"})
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
        result["events"] = self.read_jsonl(run_dir / "events.jsonl") if run_dir else []
        result["traces"] = self.read_jsonl(run_dir / "agent_traces.jsonl") if run_dir else []
        result["iteration_history"] = self.read_json(run_dir / "iteration_history.json", []) if run_dir else []
        result["ledger"] = self.read_json(run_dir / "problem_ledger.json", []) if run_dir else []
        result["critic_responses"] = [p.read_text(encoding="utf-8", errors="replace") for p in sorted(run_dir.glob("critic_response_iteration-*.txt"))] if run_dir else []
        result["proposals"] = self.proposals(run_id)
        result["logs"] = (self.data_dir / "logs" / f"{run_id}.log").read_text(encoding="utf-8", errors="replace")[-60000:] if (self.data_dir / "logs" / f"{run_id}.log").is_file() else ""
        return result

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
        return [json.loads(row[0]) for row in rows]

    def decide(self, run_id: str, test_id: str, decision: str, code: str | None = None, confirm_delete: bool = False) -> dict[str, Any]:
        if decision not in {"accepted", "rejected", "pending"}:
            raise HTTPException(422, "Decision must be accepted, rejected or pending")
        with self.store.connect() as db:
            row = db.execute("SELECT payload FROM proposals WHERE run_id=? AND test_id=?", (run_id, test_id)).fetchone()
            if not row: raise HTTPException(404, "Test proposal not found")
            proposal = json.loads(row[0])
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
                if decision == "accepted":
                    self._require_passing_validation(run_id, proposal, records[0]["code"])
                proposal["proposed_code"] = records[0]["code"]
                proposal["manual_edit"] = True
            elif decision == "accepted":
                self._require_passing_validation(run_id, proposal, None)
            proposal["decision"] = decision
            db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, test_id))
        self.store.audit(run_id, "proposal_decided", {"test_id": test_id, "decision": decision, "manual": bool(code)})
        return proposal

    def _require_passing_validation(self, run_id: str, proposal: dict[str, Any], code: str | None) -> None:
        """Accept only a proposal whose exact code passed an eligible run/preview."""
        run = self.get_run(run_id)
        if run["status"] != "completed":
            raise HTTPException(409, "A proposal can be accepted only after its run completes successfully.")
        report = run.get("report") or {}
        critic = report.get("critic") or {}
        execution = report.get("execution") or {}
        passed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                  [*critic.get("generated_passed_tests", []), *execution.get("generated_passed_tests", [])]}
        failed = {str(value).split("[", 1)[0].split("::")[-1] for value in
                  [*critic.get("generated_failed_tests", []), *execution.get("generated_failed_tests", [])]}
        name = proposal.get("name") or proposal.get("id", "").split("::")[-1]
        if code is None or code == proposal.get("proposed_code"):
            if (critic.get("accepted") is True and execution.get("exit_code") == 0
                    and name in passed and name not in failed):
                return
            raise HTTPException(409, "Acceptance requires a Critic-approved run where this exact generated test passed.")

        fingerprint = digest(code.encode("utf-8"))
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT proposal_ids,payload FROM execution_results WHERE run_id=? ORDER BY created_at DESC",
                (run_id,),
            ).fetchall()
        for row in rows:
            if proposal["id"] not in json.loads(row["proposal_ids"]):
                continue
            result = json.loads(row["payload"])
            fingerprints = result.get("preview_code_fingerprints", {})
            cases = result.get("test_cases", [])
            exact_test_passed = any(
                (case.get("name", "").split("[", 1)[0] == name)
                and case.get("status") == "passed"
                for case in cases
            )
            if (result.get("exit_code") == 0 and fingerprints.get(proposal["id"]) == fingerprint
                    and exact_test_passed):
                return
        raise HTTPException(409, "Edited test code must pass a saved preview before it can be accepted.")

    def apply(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] not in {"completed", "failed"}:
            raise HTTPException(409, "Wait for the pipeline to finish before applying tests")
        project = self.authorize_project(run["project"])
        proposals = [p for p in run["proposals"] if p["decision"] == "accepted" and p["status"] != "unchanged"]
        if not proposals:
            raise HTTPException(409, "No accepted test proposals to apply")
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
            source = original.decode("utf-8")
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
        with self.store.connect() as db:
            for proposal in proposals:
                proposal["status"] = "applied" if proposal["status"] != "deleted" else "deleted"
                db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(proposal, ensure_ascii=False), run_id, proposal["id"]))
        self.store.audit(run_id, "apply_completed", {"files": written, "tests": [p["id"] for p in proposals]})
        return {"status": "applied", "files": written, "tests": [p["id"] for p in proposals], "snapshot": snapshot_before}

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
        if not proc or proc.poll() is not None:
            raise HTTPException(409, "Run is not active")
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        with self.store.connect() as db:
            db.execute("UPDATE runs SET status='cancelled' WHERE id=?", (run_id,))
        self.store.audit(run_id, "run_cancelled", {})
        return {"status": "cancelled"}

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
                "generated_tests": critic.get("test_functions"),
                "generated_passed": critic.get("generated_tests_passed"),
                "generated_failed": critic.get("generated_tests_failed"),
                "duration_seconds": timings.get("workflow_wall_seconds", report.get("duration_seconds")),
            }
        return rows

    def preview(self, run_id: str, test_ids: list[str] | None = None, timeout: int = 120, code: str | None = None) -> dict[str, Any]:
        from sandbox.generic_runner import run_in_docker
        run = self.get_run(run_id)
        project = self.authorize_project(run["project"])
        selected = [p for p in run["proposals"] if p["decision"] != "rejected" and (not test_ids or p["id"] in test_ids)]
        if not selected: raise HTTPException(409, "No tests selected for preview")
        if code is not None and len(selected) != 1:
            raise HTTPException(422, "Edited preview accepts exactly one selected proposal.")
        selected_code: dict[str, str] = {}
        if code is not None:
            parsed = parse_tests(code, selected[0]["target"])
            if len(parsed) != 1 or parsed[0]["id"] != selected[0]["id"].split("::")[-1]:
                raise HTTPException(422, "Edited preview must contain exactly the selected test and preserve its name.")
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
                               timeout_seconds=max(1, min(1800, int(timeout))), image=image)
        proposal_ids = [p["id"] for p in selected]
        result["preview_code_fingerprints"] = {
            item["id"]: digest(selected_code.get(item["id"], item["proposed_code"]).encode("utf-8"))
            for item in selected
        }
        result_id = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute("INSERT INTO execution_results(id,run_id,created_at,proposal_ids,payload) VALUES(?,?,?,?,?)",
                       (result_id, run_id, now(), json.dumps(proposal_ids), json.dumps(result, ensure_ascii=False)))
        result["id"] = result_id
        result["proposal_ids"] = proposal_ids
        self.store.audit(run_id, "preview_finished", {"result_id": result_id, "selected": proposal_ids, "exit_code": result.get("exit_code"), "timed_out": result.get("timed_out")})
        return result

    def execution_results(self, run_id: str) -> list[dict[str, Any]]:
        run = self.get_run(run_id)
        with self.store.connect() as db:
            rows = db.execute("SELECT id,run_id,created_at,proposal_ids,payload FROM execution_results WHERE run_id=? ORDER BY created_at DESC", (run_id,)).fetchall()
        results = [{**dict(row), "source": "preview", "proposal_ids": json.loads(row["proposal_ids"]), "result": json.loads(row["payload"])} for row in rows]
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
                execution = {**execution, "coverage": (run.get("report") or {}).get("coverage_after", execution.get("coverage"))}
            results.append({"id": f"{run_id}-{digest(str(artifact.relative_to(run_dir)).encode())[:12]}", "run_id": run_id,
                            "created_at": datetime.fromtimestamp(artifact.stat().st_mtime, UTC).isoformat(), "source": "workflow",
                            "proposal_ids": proposal_ids, "result": execution, "artifact": artifact.relative_to(run_dir).as_posix()})
        if not artifacts:
            execution = (run.get("report") or {}).get("execution")
            if isinstance(execution, dict):
                tested_names = set(execution.get("generated_passed_tests", [])) | set(execution.get("generated_failed_tests", []))
                proposal_ids = [item["id"] for item in run.get("proposals", []) if item["name"] in tested_names or item["id"] in tested_names]
                results.append({"id": f"{run_id}-workflow", "run_id": run_id, "created_at": run["created_at"], "source": "workflow",
                                "proposal_ids": proposal_ids, "result": {**execution, "coverage": (run.get("report") or {}).get("coverage_after")}})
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

