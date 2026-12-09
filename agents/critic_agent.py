"""Semantic review of generated pytest suites using the configured local LLM."""

from __future__ import annotations

import json
import ast
import os
import re
from pathlib import Path
from typing import Any

from tools.llm_client import REQUEST_TIMEOUT_SECONDS, ask_llm


CRITIC_VERSION = "semantic-review-v2"
CRITIC_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_CRITIC_TIMEOUT_SECONDS", str(REQUEST_TIMEOUT_SECONDS)))


def _execution_failure_facts(output: str) -> list[dict[str, str]]:
    facts = []
    blocks = {}
    for match in re.finditer(
        r"_{5,}\s+(test_\w+)\s+_{5,}\s*\n(.*?)(?=\n_{5,}\s+test_|\n=+)",
        output,
        re.DOTALL,
    ):
        exception = next(
            (line.strip()[2:].strip() for line in match.group(2).splitlines()
             if re.match(r"\s*E\s+[A-Za-z]+Error:", line)),
            None,
        )
        if exception:
            blocks[match.group(1)] = exception
    for match in re.finditer(
        r"FAILED\s+tests/test_generated\.py::(\w+)(?:\s+-\s+([^\r\n]+))?", output
    ):
        name = match.group(1)
        facts.append({
            "test_name": name,
            "pytest_error": blocks.get(name, (match.group(2) or "pytest reported failure").strip()),
        })
    return facts


def _missing_import_findings(solution_source: str, generated_tests: str) -> list[dict[str, str]]:
    try:
        solution_tree = ast.parse(solution_source)
        tests_tree = ast.parse(generated_tests)
    except SyntaxError:
        return []

    solution_functions = {
        node.name for node in solution_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_")
    }
    imported = set()
    for node in ast.walk(tests_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "solution":
                if any(alias.name == "*" for alias in node.names):
                    imported.update(solution_functions)
            for alias in node.names:
                imported.add(alias.asname or alias.name)

    loaded = {
        node.id for node in ast.walk(tests_tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    missing_functions = sorted(solution_functions & loaded - imported)
    findings = []
    if missing_functions:
        findings.append({
            "test_name": "test suite",
            "severity": "critical",
            "reason": "Les tests utilisent des fonctions de solution.py sans les importer : " + ", ".join(missing_functions),
            "suggestion": "Ajouter un import explicite depuis solution.",
            "source": "analyse AST déterministe",
        })

    safe_test_modules = {"math", "pytest", "re", "statistics", "itertools", "collections", "string", "decimal", "fractions"}
    missing_modules = sorted((safe_test_modules & loaded) - imported)
    for module in missing_modules:
        findings.append({
            "test_name": "test suite",
            "severity": "major" if module != "pytest" else "minor",
            "reason": f"Les tests utilisent le module {module!r} sans l'importer dans leur propre fichier.",
            "suggestion": f"Ajouter `import {module}` aux tests générés.",
            "source": "analyse AST déterministe",
        })
    return findings


def analyze_test_execution(
    solution_source: str,
    generated_tests: str,
    execution: dict[str, Any],
    generated_test_count: int,
) -> dict[str, Any]:
    """Return deterministic AST and pytest evidence without requiring an LLM call."""
    counts = execution.get("tests", {})
    output = execution.get("output_tail", "")
    generated_passed = len(re.findall(r"test_generated\.py::\S+\s+PASSED", output))
    generated_failed = len(re.findall(r"test_generated\.py::\S+\s+(?:FAILED|ERROR)", output))
    if generated_passed + generated_failed == 0:
        generated_passed = max(0, int(counts.get("passed", 0)) - 1)
        generated_failed = int(counts.get("failed", 0)) + int(counts.get("errors", 0))
    denominator = generated_passed + generated_failed
    failure_facts = _execution_failure_facts(output)
    objective_findings = _missing_import_findings(solution_source, generated_tests)
    objective_findings.extend({
        "test_name": failure["test_name"],
        "severity": "critical",
        "reason": f"Échec observé par pytest : {failure['pytest_error']}",
        "suggestion": "Corriger le test généré en fonction de son erreur réelle, puis le réexécuter.",
        "source": "résultat pytest déterministe",
    } for failure in failure_facts)
    return {
        "execution_pass_rate_percent": round(100 * generated_passed / denominator, 2) if denominator else 0.0,
        "generated_tests_passed": generated_passed,
        "generated_tests_failed": generated_failed,
        "generated_test_count": generated_test_count,
        "objective_findings": objective_findings,
        "pytest_failure_facts": failure_facts,
    }


def review_generated_tests(
    task_statement: str,
    solution_source: str,
    reference_tests: str,
    generated_tests: str,
    execution: dict[str, Any],
    generated_test_count: int,
    response_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return a semantic review plus objective execution evidence and raw output."""
    test_counts = execution.get("tests", {})
    output = execution.get("output_tail", "")
    evidence_facts = analyze_test_execution(solution_source, generated_tests, execution, generated_test_count)
    output_tail = output[-1800:]
    failure_facts = evidence_facts["pytest_failure_facts"]
    generated_names = [
        node.name for node in ast.walk(ast.parse(generated_tests))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    missing_imports = [item for item in evidence_facts["objective_findings"] if item.get("source") == "analyse AST déterministe"]
    prompt = f"""Tu es le Critique-Pertinence d'un système de génération de tests Python.
Évalue les tests générés par rapport à l'énoncé, au contrat visible dans les tests de référence et à la solution de référence. Signale les valeurs attendues fausses, les entrées hors domaine non justifiées, les répétitions et les cas utiles manquants. La solution est une implémentation de référence, mais l'énoncé reste le contrat principal : distingue une erreur du test d'une éventuelle anomalie de la solution.
Les échecs pytest et imports manquants ci-dessous sont déjà des constats objectifs. Lis le code exact avant d'émettre une critique supplémentaire. N'affirme pas qu'un test manque un cas s'il contient déjà l'assertion correspondante. Ne répète pas les constats objectifs dans `issues`.

ÉNONCÉ:
{task_statement}

SOLUTION DE RÉFÉRENCE:
```python
{solution_source[:5000]}
```

TESTS DE RÉFÉRENCE:
```python
{reference_tests[:3000]}
```

TESTS GÉNÉRÉS:
```python
{generated_tests[:4000]}
```

NOMS EXACTS DES TESTS GÉNÉRÉS: {generated_names}
ÉCHECS PYTEST PAR TEST: {json.dumps(failure_facts, ensure_ascii=False)}
IMPORTS MANQUANTS DÉTECTÉS PAR AST: {json.dumps(missing_imports, ensure_ascii=False)}

RÉSULTAT PYTEST:
{json.dumps(test_counts, ensure_ascii=False)}
{output_tail}

Retourne uniquement un objet JSON compact avec cette structure exacte:
{{"semantic_score":0,"dimensions":{{"contract_relevance":0,"expected_values":0,"domain_safety":0,"diversity":0}},"issues":[{{"test_name":"nom exact du test","severity":"critical|major|minor","evidence":"extrait exact du code ou de pytest","reason":"...","suggestion":"..."}}],"summary":"..."}}
Chaque dimension est notée sur 25; semantic_score est leur somme sur 100. Maximum 3 issues, avec des champs courts. N'invente pas de défaut. Si aucun problème sémantique supplémentaire n'est visible, retourne `issues: []`.
"""
    raw = ask_llm(
        prompt,
        timeout_seconds=CRITIC_TIMEOUT_SECONDS,
        wall_timeout_seconds=CRITIC_TIMEOUT_SECONDS,
        max_output_tokens=256,
    )
    if response_path is not None:
        Path(response_path).write_text(raw, encoding="utf-8")
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise ValueError("Le Critique-Pertinence n'a pas retourné d'objet JSON.")
    review = json.loads(match.group(0))
    semantic_score = review.get("semantic_score")
    if not isinstance(semantic_score, (int, float)) or not 0 <= semantic_score <= 100:
        raise ValueError("Le score sémantique du Critique-Pertinence doit être entre 0 et 100.")

    dimensions = review.get("dimensions", {})
    dimension_names = ("contract_relevance", "expected_values", "domain_safety", "diversity")
    for name in dimension_names:
        value = dimensions.get(name)
        if not isinstance(value, (int, float)) or not 0 <= value <= 25:
            raise ValueError(f"Dimension de critique invalide: {name}.")
    dimension_total = round(sum(float(dimensions[name]) for name in dimension_names), 2)
    if abs(float(semantic_score) - dimension_total) > 1:
        raise ValueError("Le score sémantique ne correspond pas à la somme des dimensions.")

    valid_names = set(generated_names)
    supported_issues = []
    rejected_issues = []
    for issue in review.get("issues", []):
        name = issue.get("test_name")
        evidence = issue.get("evidence", "")
        if name not in valid_names or not evidence or (evidence not in generated_tests and evidence not in output):
            rejected_issues.append(issue)
        else:
            supported_issues.append(issue)
    failed_names = {fact["test_name"] for fact in failure_facts}
    acknowledged_names = {issue.get("test_name") for issue in supported_issues}
    unacknowledged_failures = sorted(failed_names - acknowledged_names)
    issue_total = len(review.get("issues", []))
    issue_grounding_rate = round(100 * len(supported_issues) / issue_total, 2) if issue_total else 100.0
    failure_acknowledgement_rate = (
        round(100 * (len(failed_names) - len(unacknowledged_failures)) / len(failed_names), 2)
        if failed_names else 100.0
    )

    # The score weights semantic review (70%) and whether generated tests execute (30%).
    combined_score = round(0.7 * semantic_score + 0.3 * evidence_facts["execution_pass_rate_percent"], 2)
    return {
        "status": "reviewed",
        "version": CRITIC_VERSION,
        "method": "revue sémantique Ollama (70%) + taux de réussite pytest des tests générés (30%)",
        "score": combined_score,
        "semantic_score": round(float(semantic_score), 2),
        "execution_pass_rate_percent": evidence_facts["execution_pass_rate_percent"],
        "generated_tests_passed": evidence_facts["generated_tests_passed"],
        "generated_tests_failed": evidence_facts["generated_tests_failed"],
        "generated_test_count": evidence_facts["generated_test_count"],
        "dimensions": dimensions,
        "issues": supported_issues,
        "objective_findings": evidence_facts["objective_findings"],
        "unsupported_llm_issues": rejected_issues,
        "pytest_failure_facts": failure_facts,
        "issue_evidence_rate_percent": issue_grounding_rate,
        "failure_acknowledgement_rate_percent": failure_acknowledgement_rate,
        "unacknowledged_failed_tests": unacknowledged_failures,
        "summary": review.get("summary", ""),
    }
