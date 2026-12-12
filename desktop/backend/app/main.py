from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from pydantic import BaseModel, Field

from .core import SmartTestService, safe_path
from .benchmarks import BenchmarkService

REPO_ROOT = Path(os.getenv("SMARTTEST_REPO_ROOT", Path(__file__).resolve().parents[3])).resolve()
DATA_DIR = Path(os.getenv("SMARTTEST_DESKTOP_DATA", Path.home() / ".smarttest-ai" / "desktop"))
service = SmartTestService(REPO_ROOT, DATA_DIR)
benchmark_service = BenchmarkService(REPO_ROOT, DATA_DIR)
app = FastAPI(title="SmartTest-AI Desktop API", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5173", "http://localhost:5173", "file://", "null"],
                   allow_credentials=False, allow_methods=["GET", "POST", "PUT"], allow_headers=["Content-Type", "Authorization"])


@app.middleware("http")
async def require_desktop_token(request, call_next):
    token = os.getenv("SMARTTEST_DESKTOP_TOKEN")
    if token and request.headers.get("authorization") != f"Bearer {token}":
        return JSONResponse({"detail": "Desktop session token is missing or invalid"}, status_code=401)
    return await call_next(request)


class RunRequest(BaseModel):
    project: str
    model: str = "qwen2.5-coder:7b"
    iterations: int = Field(default=2, ge=1, le=5)
    repair_attempts: int = Field(default=2, ge=0, le=5)
    timeout: int = Field(default=180, ge=1, le=1800)
    llm_timeout: int = Field(default=600, ge=10, le=3600)
    workflow_timeout: int = Field(default=7200, ge=60, le=86400)
    mutation_testing: bool = False
    max_mutants: int = Field(default=20, ge=1, le=100)
    agent_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)


class LLMSettingsRequest(BaseModel):
    provider: str
    model: str
    base_url: str
    temperature: float = Field(default=0, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    timeout_seconds: int = Field(default=180, ge=10, le=3600)
    max_output_tokens: int = Field(default=512, ge=32, le=8192)
    rpm_limit: int | None = Field(default=None, ge=1, le=100_000)
    tpm_limit: int | None = Field(default=None, ge=1, le=10_000_000)


class LLMSecretRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=4096)


class DecisionRequest(BaseModel):
    decision: str
    code: str | None = Field(default=None, max_length=100_000)
    confirm_delete: bool = False


class PreviewRequest(BaseModel):
    test_ids: list[str] | None = None
    timeout: int = Field(default=120, ge=1, le=1800)
    code: str | None = Field(default=None, max_length=100_000)


class EditRequest(BaseModel):
    code: str = Field(min_length=1, max_length=100_000)


class WorkspaceFileSaveRequest(BaseModel):
    project: str = Field(min_length=1, max_length=2000)
    path: str = Field(min_length=1, max_length=2000)
    content: str = Field(max_length=2_000_000)
    expected_fingerprint: str = Field(min_length=64, max_length=64)


class HumanValidationRequest(BaseModel):
    note: str = Field(default="", max_length=1000)


class CloneRequest(BaseModel):
    url: str = Field(min_length=1, max_length=500)


class LocalProjectRequest(BaseModel):
    path: str = Field(min_length=1, max_length=2000)


class BenchmarkRequest(BaseModel):
    benchmark: str = "pilot7"
    selection: Any = None
    limit: int = Field(default=20, ge=1, le=100)
    seed: int = 42
    strategies: list[str] = Field(default_factory=lambda: ["reference", "direct", "multiagent"])
    suite_profile: str = "partial"
    provider: str = "openai-compatible"
    model: str = "openai/gpt-oss-120b"
    base_url: str = "https://api.groq.com/openai/v1"
    agent_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    iterations: int = Field(default=2, ge=1, le=5)
    llm_budget: int = Field(default=6, ge=1, le=50)
    generation_tokens: int = Field(default=750, ge=64, le=8192)
    timeout: int = Field(default=180, ge=1, le=1800)
    min_quality: float = Field(default=70, ge=0, le=100)
    docker_image: str = "auto"
    swe_environment: str = "official"
    swe_split: str = "test"
    tool_first: bool = True


class CandidateReviewRequest(BaseModel):
    benchmark: str
    task_id: str
    strategy: str


@app.get("/api/benchmarks")
def benchmark_catalog():
    return benchmark_service.catalog()


@app.get("/api/benchmarks/config")
def benchmark_default_config():
    return benchmark_service.configuration_defaults()


@app.post("/api/benchmarks/prepare")
def benchmark_prepare(payload: BenchmarkRequest):
    config = benchmark_service._validate_config(payload.model_dump())
    catalog = benchmark_service.catalog()
    selected = config.get("selection") or {}
    readiness = {item["id"]: {"readiness": item["readiness"], "requested_instances": len(selected.get(item["id"], [])) or config.get("limit", 20)} for item in catalog["benchmarks"] if config["benchmark"] == "all" or config["benchmark"] == item["id"]}
    return {"valid": True, "config": config, "readiness": readiness,
            "note": "Dry preparation only: no datasets are downloaded and no API, Docker build, or benchmark workflow is started."}


@app.post("/api/benchmarks/experiments", status_code=202)
def launch_benchmark(payload: BenchmarkRequest):
    if any(str(row.get("status", "")).lower() in {"running", "queued", "pending"} for row in service.history()):
        raise HTTPException(409, "A SmartTest workflow is running. Wait for it or cancel it before starting benchmarks.")
    return benchmark_service.launch(payload.model_dump())


@app.get("/api/benchmarks/experiments")
def benchmark_history():
    return benchmark_service.history()


@app.get("/api/benchmarks/experiments/{run_id}")
def get_benchmark(run_id: str):
    return benchmark_service.get(run_id)


@app.post("/api/benchmarks/experiments/{run_id}/reevaluate-candidate")
def reevaluate_archived_benchmark_candidate(run_id: str, payload: CandidateReviewRequest):
    return benchmark_service.reevaluate_candidate(run_id, payload.benchmark, payload.task_id, payload.strategy)


@app.post("/api/benchmarks/experiments/{run_id}/cancel")
def cancel_benchmark(run_id: str):
    return benchmark_service.cancel(run_id)


@app.post("/api/benchmarks/experiments/{run_id}/resume", status_code=202)
def resume_benchmark(run_id: str, payload: BenchmarkRequest):
    return benchmark_service.launch(payload.model_dump(), resume_id=run_id)


@app.get("/api/benchmarks/experiments/{run_id}/artifact")
def benchmark_artifact(run_id: str, path: str):
    target, content = benchmark_service.artifact(run_id, path)
    return JSONResponse({"path": path, "name": target.name, "content": content.decode("utf-8", errors="replace")})


@app.get("/api/benchmarks/experiments/{run_id}/export/{fmt}")
def export_benchmark(run_id: str, fmt: str):
    from starlette.responses import Response
    name, content, media_type = benchmark_service.export(run_id, fmt)
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/health")
def health():
    return {"status": "ok", "repo_root": str(REPO_ROOT), "data_dir": str(DATA_DIR)}


@app.get("/api/settings/llm")
def get_llm_settings():
    return service.get_llm_settings()


@app.put("/api/settings/llm")
def save_llm_settings(payload: LLMSettingsRequest):
    return service.save_llm_settings(payload.model_dump())


@app.put("/api/settings/llm/credential")
def save_llm_credential(payload: LLMSecretRequest):
    return service.save_llm_credential(payload.api_key)


@app.post("/api/settings/llm/credential/delete")
def delete_llm_credential():
    return service.delete_llm_credential()


@app.post("/api/settings/llm/test-connection")
def test_llm_connection():
    return service.test_llm_connection()


@app.get("/api/projects")
def projects():
    result = []
    for base in [Path.home() / "Desktop", Path.home() / "Documents", REPO_ROOT]:
        if not base.is_dir(): continue
        try:
            for path in sorted(base.iterdir()):
                if path.is_dir() and not path.is_symlink() and not path.name.startswith((".", "$")):
                    result.append({"name": path.name, "path": str(path.resolve())})
        except OSError:
            continue
    return result[:500]


@app.post("/api/projects/clone")
def clone_project(payload: CloneRequest):
    return service.clone_github(payload.url)


@app.post("/api/projects/local")
def register_local_project(payload: LocalProjectRequest):
    return service.register_local_project(payload.path)


@app.get("/api/files")
def list_files(project: str, path: str = ""):
    root = service.authorize_project(project)
    folder = safe_path(root, path, must_exist=True) if path else root
    if not folder.is_dir(): raise HTTPException(400, "path must identify a directory")
    items = []
    for child in sorted(folder.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
        if child.is_symlink(): continue
        rel = child.relative_to(root).as_posix()
        items.append({"name": child.name, "path": rel, "directory": child.is_dir(), "size": child.stat().st_size if child.is_file() else 0})
    return items


@app.get("/api/file")
def read_file(project: str, path: str):
    root = service.authorize_project(project)
    file_path = safe_path(root, path, must_exist=True)
    if not file_path.is_file() or file_path.stat().st_size > 2_000_000:
        raise HTTPException(404 if not file_path.is_file() else 413, "file is missing or exceeds 2 MB")
    raw = file_path.read_bytes()
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(415, "Seuls les fichiers texte UTF-8 peuvent être ouverts dans Monaco.") from exc
    return {"path": path, "content": content, "fingerprint": hashlib.sha256(raw).hexdigest()}


@app.put("/api/file")
def save_file(payload: WorkspaceFileSaveRequest):
    return service.save_workspace_file(payload.project, payload.path, payload.content, payload.expected_fingerprint)


@app.post("/api/runs", status_code=202)
def create_run(payload: RunRequest):
    if benchmark_service.active():
        raise HTTPException(409, "A benchmark is running. Wait for it or cancel it before starting another Docker/LLM workload.")
    data = payload.model_dump()
    data["llm_settings"] = service.get_llm_settings()
    return {"run_id": service.start_run(data)}


@app.get("/api/runs")
def history():
    return service.history()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    return service.get_run(run_id)


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    return service.cancel(run_id)


@app.post("/api/desktop/shutdown")
def shutdown_desktop_workflows():
    """Stop owned workflow and benchmark process trees before Electron exits."""
    return {"workflows": service.cancel_active_runs(), "benchmarks": benchmark_service.cancel_active_runs()}


@app.post("/api/runs/{run_id}/proposals/{test_id}/decision")
def decide(run_id: str, test_id: str, payload: DecisionRequest):
    return service.decide(run_id, test_id, payload.decision, payload.code, payload.confirm_delete)


@app.put("/api/runs/{run_id}/proposals/{test_id}")
def save_proposal(run_id: str, test_id: str, payload: EditRequest):
    return service.save_proposal_edit(run_id, test_id, payload.code)


@app.post("/api/runs/{run_id}/proposals/{test_id}/reset")
def reset_proposal(run_id: str, test_id: str):
    return service.reset_proposal_edit(run_id, test_id)


@app.post("/api/runs/{run_id}/proposals/{test_id}/revalidate")
def revalidate_proposal(run_id: str, test_id: str, retry: bool = Query(default=False)):
    return service.revalidate_proposal(run_id, test_id, retry_unavailable=retry)


@app.get("/api/runs/{run_id}/revalidations/{job_id}")
def get_revalidation(run_id: str, job_id: str):
    return service.get_revalidation_job(run_id, job_id)


@app.post("/api/runs/{run_id}/revalidations/{job_id}/cancel")
def cancel_revalidation(run_id: str, job_id: str):
    return service.cancel_revalidation(run_id, job_id)


@app.post("/api/runs/{run_id}/revalidations/{job_id}/human-validation")
def human_validate_revalidation(run_id: str, job_id: str, payload: HumanValidationRequest):
    return service.human_validate_proposal(run_id, job_id, payload.note)


@app.post("/api/runs/{run_id}/apply")
def apply(run_id: str):
    return service.apply(run_id)


@app.post("/api/runs/{run_id}/preview")
def preview(run_id: str, payload: PreviewRequest):
    return service.preview(run_id, payload.test_ids, payload.timeout, payload.code)


@app.post("/api/runs/{run_id}/candidate-validation")
def validate_candidate(run_id: str, timeout: int = Query(default=180, ge=1, le=1800)):
    return service.validate_candidate(run_id, timeout)


@app.get("/api/runs/{run_id}/execution-results")
def execution_results(run_id: str):
    return service.execution_results(run_id)


@app.get("/api/runs/{run_id}/snapshots")
def snapshots(run_id: str):
    with service.store.connect() as db:
        return [dict(row) for row in db.execute("SELECT id,run_id,kind,created_at FROM snapshots WHERE run_id=? ORDER BY created_at DESC", (run_id,))]


@app.post("/api/snapshots/{snapshot_id}/restore")
def restore(snapshot_id: str):
    return service.restore(snapshot_id)


@app.websocket("/api/runs/{run_id}/stream")
async def stream(websocket: WebSocket, run_id: str):
    token = os.getenv("SMARTTEST_DESKTOP_TOKEN")
    if token and websocket.query_params.get("token") != token:
        await websocket.close(code=1008)
        return
    origin = websocket.headers.get("origin", "")
    if origin and not (origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost") or origin == "file://"):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    last_event = 0
    last_log = 0
    try:
        while True:
            run = service.get_run(run_id)
            events = run.get("events", [])
            for event in events[last_event:]:
                await websocket.send_json({"type": "event", "data": event})
            last_event = len(events)
            log = run.get("logs", "")
            if len(log) > last_log:
                await websocket.send_json({"type": "log", "data": log[last_log:]})
                last_log = len(log)
            await websocket.send_json({"type": "status", "data": {"status": run["status"], "error": run.get("error")}})
            if run["status"] in {"completed", "failed", "cancelled"}:
                await websocket.send_json({"type": "complete", "data": {"status": run["status"]}})
                break
            await asyncio.sleep(0.8)
    except WebSocketDisconnect:
        return

