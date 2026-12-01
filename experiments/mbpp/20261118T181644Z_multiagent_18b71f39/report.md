# MBPP — évaluation de génération de tests

- Statut : `completed`
- Split : tâches officielles 11–510
- Tâches : 1
- Référence réussie : 1/1
- Multi-agent réussi : 0/1

| Mesure moyenne par tâche | Baseline | Multi-agent | Écart |
|---|---:|---:|---:|
| Couverture lignes (%) | 100.0 | 100.0 | 0.0 |
| Critique sémantique + pytest (/100) | — | 14.0 | — |
| Score sémantique Ollama (/100) | — | 20.0 | — |
| Réussite des tests générés (%) | — | 0.0 | — |

> Protocole : MBPP test_list baseline vs baseline + LLM-generated pytest tests; not official pass@k. Méthode du critique : semantic-review-v1; ce résultat n'est pas un score pass@k.

## Résultats par tâche

| ID | Baseline | Multi-agent | Couverture avant | Couverture après | Delta | Tests générés | Critique |
|---:|---|---|---:|---:|---:|---:|---:|
| 233 | passed | failed | 100.0 | 100.0 | 0.0 | 6 | 14.0 |

Le split de test MBPP utilise les tâches 11–510. La couverture mesure l'exécution, pas à elle seule la pertinence ou la capacité des tests à détecter des défauts.
