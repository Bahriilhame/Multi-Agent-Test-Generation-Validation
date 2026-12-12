# SmartTest-AI Desktop

SmartTest-AI Desktop analyse des projets Python, propose des tests ciblés, les exécute dans un runner Docker isolé et permet de les examiner, modifier, valider puis appliquer avec contrôle humain.

## Démarrage sous Windows

Prérequis : Python 3.12, Node.js 20+, Git pour les dépôts clonés, et Docker Desktop démarré pour les exécutions. Un fournisseur LLM est requis pour les étapes agentiques; les paramètres se configurent dans **Settings**. Les clés distantes sont conservées dans le coffre d’identifiants du système.

Depuis la racine du dépôt :

```powershell
desktop\install.bat
desktop\start.bat
```

Pour installer/démarrer manuellement :

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r desktop\backend\requirements.txt
cd desktop
npm install
npm run build
npm run desktop
```

`desktop\start.bat` construit le frontend puis lance Electron et son backend FastAPI local. L’API seule peut être lancée depuis la racine avec :

```powershell
python -m uvicorn desktop.backend.app.main:app --host 127.0.0.1 --port 8765
```

La documentation Desktop détaillée est dans [desktop/README.md](desktop/README.md).

## Architecture et cycle d’exécution

```text
Electron + React + Monaco
          │ API locale
          ▼
FastAPI Desktop ── SQLite / coffre d’identifiants
          │ lance platform_cli.py
          ▼
Inspection du projet → préparation isolée → baseline Pytest/Coverage
          → Analyste → Générateur → Exécuteur Docker → Critique-Pertinence
                    ↖ réparation ciblée et bornée ↙
          → Diff Review / validation humaine / Apply
```

Le graphe LangGraph et son état sont dans `graph/`; les quatre rôles agentiques et leurs décisions sont dans `agents/generic_pipeline.py`. L’inspection et les adaptateurs sont dans `adapters/` et `tools/project_intelligence.py`; la préparation et l’exécution sont dans `sandbox/`. `platform_cli.py` est le point d’entrée partagé par Desktop et la CLI. Les API Desktop et les vues React se trouvent dans `desktop/backend/` et `desktop/src/`.

Les candidats et preuves de run sont conservés sous `experiments/projects/`; les expériences de benchmarks sont sous `experiments/benchmark-pipeline/`. Les jeux de référence HumanEval et MBPP sont sous `datasets/`. Au premier démarrage, Desktop crée automatiquement son dossier de données et les bases SQLite avec leurs schémas. Les nouveaux runs et historiques sont ensuite enregistrés dans leurs emplacements dédiés.

## Utilisation CLI facultative

L’application Desktop reste le parcours principal. Pour inspecter ou lancer le moteur partagé sans l’interface :

```powershell
python platform_cli.py inspect chemin\vers\projet
python platform_cli.py run chemin\vers\projet --iterations 2 --timeout 120
python platform_cli.py run https://github.com/organisation/projet.git
```

Une image de runner peut être fournie avec `--docker-image`. L’image automatique est préparée à partir des manifests et imports détectés, puis les tests s’exécutent sans réseau, avec restrictions Docker. Les agents ne modifient pas automatiquement les sources évaluées. L’utilisateur contrôle les changements via les fonctions HITL de Desktop.

## Benchmarks

Le laboratoire Desktop et les lanceurs de `experiments/` prennent en charge les protocoles adaptés HumanEval, MBPP et SWE-bench. Les résultats de génération de tests sont des métriques expérimentales propres au projet; ils ne sont pas assimilés aux scores officiels pass@k de HumanEval/MBPP ni à la résolution officielle de tickets SWE-bench. Les patchs SWE-bench de référence restent séparés des données présentées aux agents.

Les rapports existants sont conservés et les expériences peuvent être reprises selon leur configuration. Pour les commandes, options et limites des protocoles, voir les scripts `experiments/run_benchmarks.py`, `experiments/humaneval.py`, `experiments/mbpp.py` et `experiments/swebench.py` ainsi que `docs/EXPERIMENTS.md`.

## Développement et vérification

Depuis la racine :

```powershell
python -m pytest -q
python -m pytest desktop/backend/tests -q
```

Depuis `desktop/` :

```powershell
npm test
npm run build
npm run build:desktop
```

Ces commandes vérifient les tests, le backend, le frontend et le packaging. Un vrai run agentique nécessite Docker et un fournisseur configuré; il n’est pas lancé par ces vérifications.

La configuration pytest et les dépendances Python sont dans `pyproject.toml`, `requirements.txt`, `requirements-dev.txt` et `desktop/backend/requirements.txt`. Le runner Docker principal est `sandbox/runner/Dockerfile`; le runner de mutation est dans `sandbox/mutation/`.
