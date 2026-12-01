"""Optional local Streamlit interface for generic SmartTest-AI runs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui.live_status import NODE_LABELS, read_events, summarize_events

st.set_page_config(page_title="SmartTest-AI", page_icon="🧪", layout="wide")
st.title("SmartTest-AI")
st.caption("Analyse et améliore automatiquement les tests de projets Python dans un environnement Docker isolé.")

with st.sidebar:
    model = st.text_input("Modèle Ollama", value=os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"))
    iterations = st.slider("Nombre maximum d'itérations", 1, 5, 2)
    repair_attempts = st.slider("Réparations ciblées par itération", 0, 5, 2)
    timeout = st.number_input("Timeout des tests (secondes)", min_value=10, max_value=1800, value=120)
    llm_timeout = st.number_input("Timeout Ollama par appel (secondes)", min_value=10, max_value=1800, value=600)
    suggested_workflow_timeout = min(86400, max(900, iterations * ((4 + 4 * repair_attempts) * int(llm_timeout) + int(timeout)) + 2 * int(timeout) + 900))
    workflow_timeout = st.number_input("Timeout global du workflow (secondes)", min_value=60, max_value=86400, value=suggested_workflow_timeout, step=300)
    min_score = st.slider("Score minimal d'acceptation", 0, 100, 70)

st.info("L’image de test est construite automatiquement depuis les dépendances déclarées et les imports Python détectés. Les projets non Python sont détectés, mais leur adaptateur d’exécution n’est pas encore disponible.")

source_mode = st.radio("Projet", ["Dossier local", "Dossier sélectionné", "Archive ZIP", "Dépôt Git"], horizontal=True)
source_value = ""
if source_mode == "Dossier local":
    source_value = st.text_input("Chemin du projet sur cette machine", placeholder=r"C:\projets\mon-app")
elif source_mode == "Dossier sélectionné":
    selected_files = st.file_uploader("Sélectionner un dossier de projet", accept_multiple_files="directory", key="project_directory_upload")
    if selected_files:
        signature = tuple((file.name, len(file.getvalue())) for file in selected_files)
        if st.session_state.get("uploaded_directory_signature") != signature:
            upload_root = ROOT / "experiments" / "uploads" / uuid.uuid4().hex
            upload_root.mkdir(parents=True, exist_ok=False)
            for file in selected_files:
                relative = PurePosixPath(file.name.replace("\\", "/"))
                target = (upload_root / Path(*relative.parts)).resolve()
                if relative.is_absolute() or ".." in relative.parts or not target.is_relative_to(upload_root.resolve()):
                    raise ValueError(f"Unsafe uploaded project file path: {file.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(file.getvalue())
            st.session_state["uploaded_directory_signature"] = signature
            st.session_state["uploaded_directory_path"] = str(upload_root)
        source_value = st.session_state.get("uploaded_directory_path", "")
elif source_mode == "Archive ZIP":
    uploaded = st.file_uploader("Sélectionner une archive ZIP", type=["zip"])
    if uploaded:
        uploads = ROOT / "experiments" / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        archive_path = uploads / f"{uuid.uuid4().hex}_{Path(uploaded.name).name}"
        archive_path.write_bytes(uploaded.getvalue())
        source_value = str(archive_path)
else:
    source_value = st.text_input("URL Git HTTPS ou SSH", placeholder="https://github.com/org/repo.git")

active_run = st.session_state.get("active_run")
if st.button("Lancer l'analyse", type="primary", disabled=not source_value or active_run is not None):
    run_id = uuid.uuid4().hex
    cmd = [sys.executable, str(ROOT / "platform_cli.py"), "run", source_value,
           "--model", model, "--iterations", str(iterations), "--timeout", str(int(timeout)),
           "--repair-attempts", str(repair_attempts),
           "--llm-timeout", str(int(llm_timeout)),
           "--workflow-timeout", str(int(workflow_timeout)),
           "--min-quality", str(min_score), "--docker-image", "auto", "--run-id", run_id]
    log_path = ROOT / "experiments" / "ui_logs" / f"{run_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(cmd, cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT)
    st.session_state["active_run"] = {"process": process, "run_id": run_id, "log_path": str(log_path), "max_iterations": iterations, "workflow_timeout_seconds": int(workflow_timeout), "started_monotonic": time.monotonic()}
    st.session_state.pop("last_run", None)
    st.rerun()


def render_run_result(run: dict) -> None:
    """Render a completed run's report and captured CLI output."""
    return_code = run["return_code"]
    report_path = Path(run["report_path"]) if run.get("report_path") else None
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path and report_path.is_file() else {}
    run_dir = report_path.parent if report_path else None
    if report_path and report_path.is_file():
        status = str(report.get("status", "unknown")).upper()
        if status == "ACCEPTED":
            st.success("Tests générés validés et objectif de couverture atteint.")
        elif status in {"REJECTED", "PARTIAL", "NOT_ACCEPTED"}:
            st.warning("Tests générés non acceptés. Consulte les échecs et la meilleure itération ci-dessous.")
        else:
            st.error(f"Le workflow s'est terminé avec le statut {report.get('status', 'inconnu')}.")
        col1, col2, col3 = st.columns(3)
        col1.metric("Statut", report.get("status", "inconnu"))
        before = report.get("coverage_before")
        after = report.get("coverage_after")
        col2.metric("Couverture initiale", f"{before:.1f}%" if before is not None else "n/d")
        col3.metric("Couverture finale", f"{after:.1f}%" if after is not None else "n/d")
        if report.get("outcome"):
            st.write(f"Qualification du résultat : **{report['outcome']}**")
        coverage_goal = report.get("coverage_goal", {})
        if coverage_goal:
            st.write(f"Objectif couverture : **{coverage_goal.get('status', 'inconnu')}**")
            if coverage_goal.get("already_complete_at_baseline"):
                st.info("La couverture était déjà complète au départ. Le workflow a quand même exécuté et fait critiquer les tests générés.")
            if coverage_goal.get("best_iteration") is not None:
                st.write(f"Meilleure itération : **{coverage_goal['best_iteration']}**")
        if report.get("critic"):
            st.json(report["critic"])
        st.write(f"Rapport : `{report_path}`")
        if report.get("iteration_history"):
            st.markdown("#### Progression des itérations")
            st.dataframe(report["iteration_history"], use_container_width=True, hide_index=True)
        if report.get("problem_ledger"):
            st.markdown("#### Problèmes suivis et vérification")
            st.dataframe([
                {key: task.get(key) for key in (
                    "id", "category", "priority", "owner", "file", "test", "diagnosis",
                    "expected_action", "action_result", "attempts", "status", "verification",
                )}
                for task in report["problem_ledger"]
            ], use_container_width=True, hide_index=True)
        if report.get("mutation_results"):
            mutation = report["mutation_results"]
            st.caption(f"Mutation testing : {mutation.get('status', 'not_run')} — {mutation.get('reason', 'voir les détails du rapport')}")
        traces_path = run_dir / "agent_traces.jsonl" if run_dir else None
        if traces_path and traces_path.is_file():
            with st.expander("Travail et échanges réels entre agents", expanded=False):
                for line in traces_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        trace = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    st.markdown(f"**Itération {int(trace.get('iteration', 0)) + 1} · {trace.get('role', trace.get('agent'))}**")
                    if int(trace.get("repair_attempt", 0)) > 0:
                        st.caption(f"Correction ciblée n° {trace['repair_attempt']}")
                    if trace.get("inputs"):
                        st.caption("Entrées reçues")
                        st.json(trace["inputs"])
                    if trace.get("tools_used"):
                        st.caption("Outils réellement utilisés")
                        st.write(", ".join(trace["tools_used"]))
                    if trace.get("actions"):
                        st.caption("Actions réalisées")
                        st.write(trace["actions"])
                    if trace.get("output_summary"):
                        st.caption("Résultat produit")
                        st.json(trace["output_summary"])
                    if trace.get("messages"):
                        st.caption("Messages transmis")
                        st.json(trace["messages"])
                    st.divider()
        if status in {"ERROR", "TIMEOUT"} and report.get("error"):
            st.error(report["error"])
        docker_log = run_dir / "iteration-0" / "logs" / "pytest-docker.txt"
        if not docker_log.is_file():
            docker_logs = sorted(run_dir.glob("iteration-*/logs/pytest-docker.txt"))
            docker_log = docker_logs[-1] if docker_logs else run_dir / "baseline" / "logs" / "pytest-docker.txt"
        st.caption("Le conteneur de test est éphémère et s’arrête après pytest. Les résultats restent enregistrés dans le dossier du run.")
        if docker_log.is_file():
            with st.expander("Journal pytest exécuté dans Docker"):
                st.code(docker_log.read_text(encoding="utf-8", errors="replace")[-20000:], language="text")
        junit_log = docker_log.with_name("pytest.xml")
        if junit_log.is_file():
            st.write(f"Détails JUnit : `{junit_log}`")
        generated = report.get("best_generated_tests_file")
        if generated and Path(generated).is_file():
            with st.expander("Meilleurs tests générés"):
                st.code(Path(generated).read_text(encoding="utf-8", errors="replace"), language="python")
    else:
        st.error(f"Le workflow s'est terminé avec le code {return_code}.")
        errors = report.get("errors", [])
        if errors:
            st.error(errors[-1])
        elif report.get("error"):
            st.error(report["error"])
    if run.get("output"):
        with st.expander("Sortie détaillée"):
            st.code(run["output"][-10000:] or "Aucune sortie", language="text")


def render_live_run() -> None:
    active = st.session_state.get("active_run")
    if not active:
        return
    process = active["process"]
    run_id = active["run_id"]
    matches = list((ROOT / "experiments" / "projects").glob(f"*/{run_id}/events.jsonl"))
    events = read_events(matches[0]) if matches else []
    steps = summarize_events(events)

    if process.poll() is not None:
        output = Path(active["log_path"]).read_text(encoding="utf-8", errors="replace") if Path(active["log_path"]).exists() else ""
        reports = list((ROOT / "experiments" / "projects").glob(f"*/{run_id}/report.json"))
        st.session_state["last_run"] = {
            "run_id": run_id,
            "return_code": process.returncode,
            "output": output,
            "report_path": str(reports[0]) if reports else None,
        }
        st.session_state.pop("active_run", None)
        st.rerun()

    st.subheader("Cycle de vie du workflow")
    if not steps:
        st.info("Préparation du projet : copie locale, extraction ZIP ou clonage Git…")
        return

    current = next((step for step in reversed(steps) if step["status"] == "running"), None)
    elapsed_total = max(0, int(time.monotonic() - active.get("started_monotonic", time.monotonic())))
    elapsed_text = f"{elapsed_total // 60} min {elapsed_total % 60:02d} s"
    global_budget = int(active.get("workflow_timeout_seconds", 0))
    if global_budget:
        elapsed_text += f" / {global_budget // 60} min globales"
    if current:
        iteration_text = f" · itération {current['iteration'] + 1}" if current["node"] in {"analyst", "generator", "validation", "critic"} else ""
        started = current.get("started_at")
        phase_elapsed = ""
        if started:
            try:
                seconds = max(0, int((datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds()))
                phase_elapsed = f" · depuis {seconds // 60} min {seconds % 60:02d} s"
            except ValueError:
                pass
        st.info(f"En cours : **{current['label']}**{iteration_text}{phase_elapsed} · durée totale {elapsed_text}")
    else:
        latest = steps[-1]
        if process.poll() is None:
            st.info(f"Transition vers la prochaine phase · dernière phase : **{latest['label']}** · durée totale {elapsed_text}")

    by_key = {(step["node"], step["iteration"]): step for step in steps}

    def phase_line(node: str, iteration: int = 0) -> str:
        step = by_key.get((node, iteration))
        if not step:
            return f"⏳ {NODE_LABELS[node]}"
        marker = {"completed": "✅", "partial": "⚠️", "running": "🔄", "failed": "❌", "pending": "⏳"}[step["status"]]
        detail = f" — {step['detail']}" if step.get("detail") else ""
        if step.get("started_at") and step.get("finished_at"):
            try:
                seconds = max(0, int((datetime.fromisoformat(step["finished_at"]) - datetime.fromisoformat(step["started_at"])).total_seconds()))
                detail += f" · {seconds // 60} min {seconds % 60:02d} s"
            except ValueError:
                pass
        return f"{marker} {NODE_LABELS[node]}{detail}"

    st.markdown("#### Démarrage et analyse")
    st.write(phase_line("environment"))
    st.write(phase_line("dependencies"))
    st.write(phase_line("baseline"))
    st.write(phase_line("analyze"))
    max_iterations = int(active.get("max_iterations", 1))
    observed_iterations = max((step["iteration"] for step in steps if step["node"] in {"generator", "validation", "critic"}), default=-1) + 1
    count = max(1, observed_iterations, max_iterations if process.poll() is None else observed_iterations)
    for iteration in range(count):
        st.markdown(f"#### Itération {iteration + 1}" + (f" / {max_iterations}" if process.poll() is None else ""))
        columns = st.columns(4)
        for column, node in zip(columns, ("analyst", "generator", "validation", "critic")):
            column.markdown(phase_line(node, iteration))
        repair_step = by_key.get(("repair", iteration))
        if repair_step and repair_step["status"] != "pending":
            st.write(phase_line("repair", iteration))
        if iteration in {step["iteration"] for step in steps if step["node"] == "retry"}:
            st.caption(f"↻ Critique terminée : préparation de l’itération {iteration + 2}")
    st.write(phase_line("finalize"))

    traced = [event for event in events if event.get("status") in {"completed", "partial", "failed"} and (event.get("role") or event.get("messages"))]
    if traced:
        with st.expander("Travail et échanges réels entre agents", expanded=False):
            for event in traced:
                st.markdown(f"**Itération {int(event.get('iteration', 0)) + 1} · {event.get('role', NODE_LABELS.get(event.get('node'), event.get('node')))}**")
                if int(event.get("repair_attempt", 0)) > 0:
                    st.caption(f"Correction ciblée n° {event['repair_attempt']}")
                if event.get("inputs"):
                    st.caption("Entrées reçues")
                    st.json(event["inputs"])
                if event.get("tools_used"):
                    st.caption("Outils réellement utilisés")
                    st.write(", ".join(event["tools_used"]))
                if event.get("actions"):
                    st.caption("Actions réalisées")
                    st.write(event["actions"])
                if event.get("output_summary"):
                    st.caption("Résultat produit")
                    st.json(event["output_summary"])
                if event.get("messages"):
                    st.caption("Messages transmis")
                    st.json(event["messages"])
                st.divider()


if st.session_state.get("active_run"):
    @st.fragment(run_every="1s")
    def live_run_fragment():
        render_live_run()

    live_run_fragment()
elif st.session_state.get("last_run"):
    render_run_result(st.session_state["last_run"])

st.divider()
st.subheader("Runs récents")
run_reports = sorted((ROOT / "experiments" / "projects").glob("*/*/report.json"), key=lambda p: p.stat().st_mtime, reverse=True)
for path in run_reports[:10]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        st.write(f"**{path.parent.parent.name} / {path.parent.name}** — {report.get('status', 'inconnu')} — score critique: {(report.get('critic') or {}).get('score', 'n/a')}")
    except (OSError, json.JSONDecodeError):
        continue
