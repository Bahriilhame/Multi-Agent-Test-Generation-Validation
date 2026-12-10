"""Recompute an audit report from archived Desktop MBPP runs only.

This utility is read-only for the benchmark artifact root: it performs no LLM,
Docker, dataset, or workflow operation. It writes a versioned derived report to
the repository's experiments/reports directory.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any


RUNS = {
    "16": "20261210T023348Z_desktop_34b23246",
    "453": "20261210T024353Z_desktop_8cc8ff0c",
    "117": "20261210T024707Z_desktop_39ec18d2",
}


def read(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def coverage(execution: dict[str, Any] | None) -> dict[str, Any]:
    totals = ((execution or {}).get("coverage") or {}).get("totals") or {}
    line = totals.get("percent_statements_covered")
    if line is None and totals.get("num_statements"):
        line = round(100 * totals.get("covered_lines", 0) / totals["num_statements"], 2)
    return {"line": line, "branch": totals.get("percent_branches_covered"), "combined": totals.get("percent_covered"),
            "covered_statements": totals.get("covered_lines"), "statement_denominator": totals.get("num_statements"),
            "covered_branches": totals.get("covered_branches"), "branch_denominator": totals.get("num_branches")}


def generated_functions(source: str | None) -> int | None:
    if not source:
        return None
    try:
        return sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
                   for node in ast.walk(ast.parse(source)))
    except SyntaxError:
        return None


def strategy_artifacts(run_root: Path, task_id: str, strategy: str, record: dict[str, Any]) -> dict[str, Any]:
    task_root = run_root / "mbpp" / task_id
    strategy_root = task_root / strategy
    graph_root = strategy_root / "graph" if strategy == "multiagent" else strategy_root
    if strategy == "multiagent":
        iterations = read(graph_root / "iteration_history.json", []) or []
        exec_path = graph_root / f"iteration-{max(0, len(iterations)-1)}" / "logs" / "execution-result.json"
        if not exec_path.is_file():
            exec_path = graph_root / "baseline" / "logs" / "execution-result.json"
        generated_path = graph_root / "generated_tests" / "test_generated_final.py"
    else:
        iterations = read(strategy_root / "common-evaluator" / "iteration_history.json", []) or []
        exec_path = strategy_root / "pytest-generated" / "logs" / "execution-result.json"
        if strategy == "reference":
            exec_path = strategy_root / "pytest" / "logs" / "execution-result.json"
        generated_path = next(iter(sorted((strategy_root / "pytest-generated" / "runtime" / "app" / "tests" / "smarttest_generated").glob("*.py"))), None) if strategy != "reference" and (strategy_root / "pytest-generated" / "runtime" / "app" / "tests" / "smarttest_generated").is_dir() else None
    execution = record.get("execution") or read(exec_path, {}) or {}
    if strategy == "multiagent" and not execution.get("coverage"):
        execution = read(exec_path, {}) or execution
    generated = record.get("generated_tests")
    if generated is None and isinstance(generated_path, Path) and generated_path.is_file():
        generated = generated_path.read_text(encoding="utf-8", errors="replace")
    common = record.get("common_evaluation") or {}
    common_critic = common.get("critic") or {}
    common_status = common_critic.get("assessment_status") or common.get("assessment_status")
    critic = record.get("critic") or record.get("internal_critic") or {}
    if strategy == "multiagent":
        graph_report = read(graph_root / "report.json", {}) or {}
        critic = graph_report.get("critic") or critic
    mutation = record.get("mutation") or {}
    holdout_path = task_root / "evaluator_holdout" / strategy / "pytest" / "logs" / "execution-result.json"
    holdout = read(holdout_path, {}) or {}
    holdout_cases = [case for case in holdout.get("test_cases", []) if not case.get("generated")]
    holdout_passed = sum(case.get("status") == "passed" for case in holdout_cases)
    common_call_file = task_root / "direct" / "common-evaluator" / "llm_calls.json" if strategy == "direct" else (graph_root / "common-evaluator" / "llm_calls.json" if strategy == "multiagent" else None)
    common_call_rows = (read(common_call_file, {}) or {}).get("calls", []) if common_call_file else []
    missing_usage_calls = sum(call.get("prompt_tokens") is None or call.get("output_tokens") is None for call in common_call_rows)
    if strategy == "reference":
        reported_passed, reported_failed = execution.get("passed"), execution.get("failed")
    else:
        reported_passed, reported_failed = execution.get("generated_passed", execution.get("passed")), execution.get("generated_failed", execution.get("failed"))
    tokens_record = record.get("tokens")
    if strategy == "direct" and record.get("status") == "error" and not record.get("llm_calls"):
        tokens_record = {"prompt": None, "output": None}
    return {
        "status": record.get("status"), "quality_status": record.get("quality_status"),
        "common_status": common.get("status"), "common_assessment_status": common_status,
        "common_technical_score": common_critic.get("heuristic_score"),
        "common_semantic_score": common_critic.get("semantic_score"),
        "common_global_score": common_critic.get("score") if common_status == "evaluated" and isinstance(common_critic.get("semantic_score"), (int,float)) else None,
        "common_error": common_critic.get("critic_schema_error"),
        "internal_score": critic.get("score"), "internal_semantic_score": critic.get("semantic_score"),
        "execution": {"exit_code": execution.get("exit_code"), "collected": execution.get("collected"),
                      "passed": reported_passed, "failed": reported_failed,
                      "duration_seconds": execution.get("duration_seconds"), "coverage": coverage(execution)},
        "generated_test_functions": generated_functions(generated),
        "generated_tests": generated,
        "visible_checks": (read(task_root / "task_results.json", {}) or {}).get("reference_suite_split", {}).get("initial_checks"),
        "holdout_checks": len(holdout_cases), "holdout_passed": holdout_passed,
        "holdout_result": "pass" if holdout_cases and holdout_passed == len(holdout_cases) else "fail" if holdout_cases else "n/a",
        "mutation": {"global_score": mutation.get("mutation_score"), "global_killed": mutation.get("killed"),
                     "global_denominator": mutation.get("mutants_executed"),
                     "incremental_score": mutation.get("incremental_mutation_score"),
                     "incremental_killed": mutation.get("incremental_killed"),
                     "incremental_denominator": mutation.get("incremental_mutants_executed"),
                     "baseline_already_killed": mutation.get("baseline_already_killed")},
        "llm_calls_reported": record.get("llm_calls"),
        "llm_calls_inferred_minimum": 1 if strategy == "direct" and record.get("status") == "error" and not record.get("llm_calls") else None,
        "tokens": tokens_record, "common_call_usage_missing": missing_usage_calls,
        "provider_retries": record.get("provider_retries"), "quota_wait_seconds": record.get("provider_retry_wait_seconds"),
        "duration_seconds": record.get("duration_seconds"), "pipeline_llm_duration_seconds": record.get("llm_duration_seconds"),
        "iteration_history": iterations,
        "repair_targets_per_iteration": [row.get("repair_targets", []) for row in iterations],
        "generation_mode_per_iteration": [row.get("generation_mode") for row in iterations],
        "holdout_visibility_audit": record.get("holdout_visibility_audit"),
        "error_phase": record.get("error_phase"), "error": record.get("error"),
        "artifact_directory": str(graph_root if strategy == "multiagent" else strategy_root),
    }


def build_report(root: Path) -> dict[str, Any]:
    runs = {}
    for task_id, run_id in RUNS.items():
        run_root = root / run_id
        task_root = run_root / "mbpp" / task_id
        task = read(task_root / "task_results.json", {}) or {}
        manifest = read(run_root / "manifest.json", {}) or {}
        records = task.get("strategies", {})
        strategies = {strategy: strategy_artifacts(run_root, task_id, strategy, records.get(strategy, {}))
                      for strategy in ("reference", "direct", "multiagent") if strategy in records}
        runs[task_id] = {"run_id": run_id, "task_artifacts": str(task_root),
                         "protocol": {key: manifest.get(key) for key in ("protocol_version", "model", "suite_profile", "seed", "iterations", "llm_budget", "generation_token_budget", "quality_threshold", "docker_image", "agent_profiles")},
                         "suite_split": task.get("reference_suite_split"), "strategies": strategies}
    return {"metric_version": "2.0-derived-audit", "source_root": str(root), "runs": runs}


def render(report: dict[str, Any]) -> str:
    lines = [
        "# Audit des trois runs MBPP Desktop · Groq / GPT-OSS-120B", "",
        "Dérivé en lecture seule depuis les répertoires d’artefacts indiqués. Metric version 2.0 : couverture lignes = statements exécutés; branches séparées; combined Coverage.py conservée séparément. Mutation globale et incrémentale ont leurs dénominateurs distincts. Les artefacts originaux n’ont pas été réécrits.", "",
        "## Résultats recalculés", "",
        "| MBPP | Stratégie | État d’exécution | Verdict Critique commun | Technique / sémantique / global | Tests générés passés/échoués | Couverture lignes / branches / combinée | Mutation globale k/n · incrémentale k/n (score) | Holdout officiel passés/total | Appels (rapport) | Tokens entrée/sortie | Retries / attente quota | Durée totale s |",
        "|---:|---|---|---|---|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for task_id, task in report["runs"].items():
        for strategy, row in task["strategies"].items():
            cov = row["execution"]["coverage"]
            mutation = row["mutation"]
            global_mut = f"{mutation.get('global_killed')}/{mutation.get('global_denominator')} ({mutation.get('global_score')}%)"
            inc_mut = "n/a" if not mutation.get("incremental_denominator") else f"{mutation.get('incremental_killed')}/{mutation.get('incremental_denominator')} ({mutation.get('incremental_score')}%)"
            passed, failed = row["execution"].get("passed"), row["execution"].get("failed")
            tokens = row.get("tokens") or {}
            scores = f"{row.get('common_technical_score') if row.get('common_technical_score') is not None else 'n/a'} / {row.get('common_semantic_score') if row.get('common_semantic_score') is not None else 'n/a'} / {row.get('common_global_score') if row.get('common_global_score') is not None else 'n/a'}"
            calls_display = str(row.get("llm_calls_reported", "n/a"))
            if row.get("llm_calls_inferred_minimum"):
                calls_display += f" (≥{row['llm_calls_inferred_minimum']} inféré; télémétrie absente)"
            lines.append(f"| {task_id} | {strategy} | {row.get('status')} | {(row.get('common_status') or 'n/a')} | {scores} | {passed if passed is not None else 'n/a'}/{failed if failed is not None else 'n/a'} | {cov.get('line') if cov.get('line') is not None else 'n/a'} / {cov.get('branch') if cov.get('branch') is not None else 'n/a'} / {cov.get('combined') if cov.get('combined') is not None else 'n/a'} | {global_mut} · {inc_mut} | {row.get('holdout_passed')}/{row.get('holdout_checks')} | {calls_display} | {tokens.get('prompt', 'n/a')}/{tokens.get('output', 'n/a')} | {row.get('provider_retries', 'n/a')} / {row.get('quota_wait_seconds', 'n/a')} | {row.get('duration_seconds', 'n/a')} |")
    lines.extend([
        "", "## Causes et interprétation", "",
        "### MBPP/16", "",
        "Les trois stratégies ont un résultat exécutable. La référence est à 83,33 % statements et 50 % branches; Coverage.py `percent_covered=75 %` est le ratio combiné, pas la couverture lignes. Direct et multi-agent atteignent 100 % statements/branches. Le Critique commun a évalué les deux candidats : direct 98 global (technique 100, sémantique 92), multi-agent 93 (technique 100, sémantique 72), tous deux acceptés au seuil configuré. Le multi-agent a produit deux tests unitaires valides; la suite directe en a cinq, plus variés. Les deux n’ont détecté qu’un mutant incrémental supplémentaire sur un dénominateur de 1; ce n’est pas un score général de mutation.",
        "", "### MBPP/453", "",
        "Le run direct a été classé `error` avec `Erreur syntaxique ... expected '(' ... line 9`. Son code de réponse et sa télémétrie d’appel ne sont pas archivés dans ce run (llm_calls=0 dans task_results); le prompt est conservé. La cause syntaxique exacte dans le texte généré ne peut donc pas être vérifiée a posteriori. Le correctif code ajouté archive maintenant la réponse brute et l’appel avant la validation syntaxique, sans ajouter de réparation à la stratégie directe.",
        "Le multi-agent passe 2 tests et couvre les 20/20 statements et 10/10 branches. Son score interne composite est 92,25 (heuristique/technique 100, sémantique 69), sous le minimum sémantique de 70; il propose des tests pour 0, négatifs et 60 avec des valeurs attendues non démontrées par le contrat ou les preuves fournies. Le validateur marque donc la pertinence incertaine et ne route pas de cible de réparation. Le Critique commun échoue avant l’évaluation sémantique : Groq HTTP 400 `json_validate_failed`, avec deux retries/attentes consignés (38 s au total). Le `100` de l’objet commun est technique/heuristique uniquement; aucun score global comparable n’existe.",
        "", "### MBPP/117", "",
        "La génération directe fournit six tests : cinq passent, `test_special_float_strings` échoue parce que la fonction renvoie la chaîne `NaN` et `math.isnan()` reçoit un `str`. Le comportement de la source `isalpha()` préserve les chaînes alphabétiques; l’exigence que `NaN`/`inf` deviennent des floats n’est pas établie par le contrat visible. Le Critique commun donne technique 49, sémantique 91 et global 59,5, rejeté à cause de l’échec d’exécution; 100 % de couverture ne compense pas un test défaillant.",
        "Le multi-agent a rejeté sa première proposition (score interne composite 93,75, heuristique/technique 100, sémantique 75) après que le Critique a classé comme défaut majeur du code l’appel `.isalpha()` sur non-chaînes, sans contrat d’entrée prouvant que les non-chaînes sont valides; il a aussi classé l’entrée invalide et la liste vide en incertitudes. Il a pourtant fourni des feedbacks de réparation génériques sans `repair_targets`, et l’historique confirme `repair_attempt=0`. L’itération 2 est `COVERAGE_IMPROVEMENT`, pas réparation : la couverture était déjà 100 %, aucune cible n’est déclarée et les deux nouveaux cas alpha doublonnent fonctionnellement les deux premiers. Le score interne monte à 95,25 (sémantique 81), mais ce n’est pas une preuve de gain de couverture ni de réparation. L’évaluateur commun est ensuite limité par HTTP 429 TPM (limite 8000, requête demandant 4676 tokens), après 2 retries/27 s d’attente; technique 100 disponible, sémantique et global indisponibles, verdict `uncertain`. Le statut interne `ACCEPTED` ne doit pas être confondu avec ce verdict commun incertain.",
        "", "## Comparabilité, suites et ressources", "",
        "Les manifests partagent modèle, instance officielle, seed 42, suite MBPP partielle (2 checks visibles / 1 réservé), seuil 70, images/configurations consignées et profils d’agents. Les appels réels indiquent 2048 tokens effectifs pour Analyste/Générateur/Critique, malgré le champ global `generation_token_budget=750`; les profils par rôle (2048) ont priorité sur cette valeur de repli. `analyst_repair=250` et `critic_json_repair=250` figurent dans le manifeste mais ne sont pas appelés dans ces traces. Les trois stratégies partagent la partition de tests (hashes de suite identiques par instance). Le holdout est un fragment public, pas un oracle privé; l’audit d’exposition n’a vérifié que les chaînes exactes et ne peut exclure la fuite sémantique ou le pré-entraînement.",
        "Les résultats de qualité commune sont comparables uniquement lorsque les deux candidats ont produit des tests exécutables et que l’évaluateur commun a répondu : MBPP/16 oui; MBPP/117 multi-agent non; MBPP/453 aucun candidat direct exécutable et le Critique commun multi-agent indisponible. Il n’existe donc pas de comparaison commune complète sur les trois tâches. Les échecs restent des données, pas des exclusions masquées.",
        "", "## Métriques corrigées et limites de recalcul", "",
        "Le rapport JSON voisin recalcule les valeurs par stratégie à partir des `execution-result.json`, des `coverage.json` inclus, des rapports de mutation, historiques, évaluations et sorties holdout. Les huit exécutions holdout disponibles affichent 1/1 contrôle officiel passé pour les candidats exécutables; les autres rapports montrent la suite candidate séparément. Mutation MBPP/453 multi-agent = global 3/3 mais incrémental 0/0 (les 3 mutants étaient déjà tués par la suite visible); MBPP/117 multi-agent = global 1/1 mais incrémental 0/0. Dans les deux cas, afficher 100 % comme apport incrémental serait faux.",
        "Les appels common-evaluator ayant échoué à cause du quota/schéma ont une entrée d’erreur mais pas de tokens mesurés; les tokens globaux consignés pour 453/117 couvrent seulement les appels pipeline réussis. Ils ne représentent donc pas la consommation complète. Les scores et couvertures des tests exécutés sont recalculables depuis les artefacts. Pour MBPP/453 direct, l’absence du corps brut et du fichier `llm_calls.json` empêche de vérifier le détail syntaxique, les tokens, le finish_reason et la durée fournisseur; seule l’erreur de validation enregistrée et la durée totale subsistent. Les appels common-evaluator 453/117 ont conservé les erreurs et le nombre de retries mais aucun usage de tokens réponse; ces tokens ne sont pas reconstructibles sans re-exécution. Aucun run n’a été relancé pour cet audit.",
        "", "## Fichiers de preuve consultés", "",
        "`manifest.json`, `task_results.json`, `report.json`, `iteration_history.json`, `problem_ledger.json`, réponses et prompts Critique/Analyste, `llm_calls.json`, `evaluation.json`, `coverage.json`, `execution-result.json`, `pytest-docker.txt`, `mutation_results.json` et résultats `evaluator_holdout` sous chaque dossier de run. Les répertoires d’origine restent inchangés.", "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(r"E:\SmartTest-AI\benchmark-pipeline"))
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "reports")
    args = parser.parse_args()
    report = build_report(args.root)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stem = "mbpp-groq-desktop-audit-20261210"
    (args.output_dir / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output_dir / f"{stem}.md").write_text(render(report), encoding="utf-8")
    print(f"Wrote derived audit report for {len(report['runs'])} instances to {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

