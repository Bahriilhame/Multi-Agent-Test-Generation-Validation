"""Read and summarize the generic workflow's append-only event log."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

NODE_LABELS = {
    "environment": "Préparation automatique de l’environnement",
    "dependencies": "Installation des dépendances du projet",
    "baseline": "Tests existants et couverture initiale",
    "analyze": "Analyse du projet et couverture initiale",
    "analyst": "Plan de tests priorisé par l’Analyste-Couverture",
    "generator": "Génération des tests avec Ollama",
    "validation": "Exécution des tests dans Docker",
    "critic": "Évaluation de la qualité des tests",
    "retry": "Préparation de l’itération suivante",
    "repair": "Correction ciblée d’un problème",
    "problem_router": "Affectation et vérification des problèmes",
    "finalize": "Création du rapport final",
}
NODE_ALIASES = {"generate": "generator", "execute": "validation"}


def read_events(path: Path) -> list[dict[str, Any]]:
    """Return valid JSONL events; tolerate a partially written final line."""
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            event["node"] = NODE_ALIASES.get(event.get("node"), event.get("node"))
            if event.get("node") in NODE_LABELS:
                events.append(event)
    return events


def summarize_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse started/completed pairs into one row per node and iteration."""
    steps: dict[tuple[str, int], dict[str, Any]] = {}
    for event in events:
        node = NODE_ALIASES.get(event["node"], event["node"])
        iteration = int(event.get("iteration", 0))
        key = (node, iteration)
        step = steps.setdefault(key, {
            "node": node,
            "label": NODE_LABELS[node],
            "iteration": iteration,
            "status": "pending",
            "started_at": None,
            "finished_at": None,
            "error": None,
            "detail": None,
            "role": None,
            "inputs": None,
            "tools_used": [],
            "actions": [],
            "output_summary": None,
            "messages": [],
        })
        status = event.get("status")
        if status == "started":
            step["status"] = "running"
            step["started_at"] = event.get("timestamp")
        elif status in {"completed", "partial", "failed"}:
            step["status"] = status
            step["finished_at"] = event.get("timestamp")
            step["error"] = event.get("error")
            step["detail"] = event.get("detail") or event.get("error")
            step["role"] = event.get("role")
            step["inputs"] = event.get("inputs")
            step["tools_used"] = event.get("tools_used", [])
            step["actions"] = event.get("actions", [])
            step["output_summary"] = event.get("output_summary")
            step["messages"] = event.get("messages", [])
    return list(steps.values())
