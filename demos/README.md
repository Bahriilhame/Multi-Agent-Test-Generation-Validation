# Projets de démonstration SmartTest-AI

Les deux exemples sont volontairement petits et indépendants. Ils servent à présenter les capacités actuelles du pipeline Python/pytest; les runs réels avec Ollama et Docker restent à exécuter manuellement.

## A — `python_functions` : tests unitaires

### Présentation

`calculator.py` expose `average(values)` et `clamp(value, lower, upper)`. Le module couvre une fonction statistique simple et une fonction avec bornes et précondition. Les tests de référence vérifient la moyenne et le rejet de l'entrée vide.

### Ce qu'on veut montrer

- L'inventaire AST des deux fonctions et de leurs signatures.
- Des scénarios unitaires autour des cas normaux, limites et invalides.
- Des assertions sur valeur de retour et exception, sans dépendance externe.
- L'exécution pytest et le delta de couverture mesuré par coverage.py.

Un test généré réussi est une exécution correcte du test dans l'environnement courant, pas une preuve de pertinence métier. Le run archivé du 7 décembre indique cinq tests générés réussis, un score combiné de 85,75 et un score sémantique de 43/100. Son statut `ACCEPTED` a été calculé avant l'ajout du seuil sémantique minimal de 50; selon la règle actuelle, ce résultat n'est pas suffisamment évalué pour être accepté. Le run n'a pas été relancé ni réécrit. Présenter ces chiffres comme historiques et non comme le résultat d'un nouveau run.

## B — `flask_api` : tests d'intégration

### Présentation et architecture

L'API Flask expose `POST /tasks` et `GET /tasks`. Le flux de création traverse la route Flask, `TaskService`, `TaskRepository` et SQLite. Chaque test utilise une base SQLite temporaire indépendante; aucun service externe n'est contacté.

```text
HTTP (Flask test client) → route → service (validation) → repository → SQLite
```

Les tests marqués `smarttest_unit` testent directement les règles du service avec un repository de remplacement. Les tests `smarttest_integration` utilisent le client HTTP réel, le service et une vraie base SQLite temporaire; l'un vérifie aussi la ligne persistée après la requête.

### Fonctionnalités et tests de référence

- Création d'une tâche avec titre normalisé et réponse HTTP 201.
- Lecture de la liste et persistance dans SQLite.
- Rejet de corps JSON invalide, titre vide ou de type incorrect avec HTTP 400.
- Tests unitaires des règles de titre et tests d'intégration traversant plusieurs couches.

## Vérifications locales reproductibles

Depuis la racine du dépôt, avec le venv Python du projet actif :

```powershell
python -m pytest .\demos\python_functions\tests -q
python -m pytest .\demos\flask_api\tests -q
python platform_cli.py inspect .\demos\python_functions
python platform_cli.py inspect .\demos\flask_api
```

Les commandes pytest sont des tests locaux déterministes. `inspect` ne démarre pas le workflow. Pour classifier les tests Flask dans le rapport SmartTest-AI, les fonctions portent `@pytest.mark.smarttest_unit` ou `@pytest.mark.smarttest_integration`; le marqueur d'intégration signifie ici qu'au moins deux couches réelles interagissent, non simplement que Flask test client est utilisé.

## Mesures à présenter

Pour chaque run, relever séparément les tests de référence et générés, les types unit/integration, les résultats pytest/JUnit, la couverture ligne et branche avant/après, le verdict du Critic, les appels LLM et les durées. Le pipeline actuel mesure une couverture globale; il ne produit pas une couverture séparée unit vs integration. Ne pas déduire la qualité fonctionnelle d'un gain de couverture seul.
