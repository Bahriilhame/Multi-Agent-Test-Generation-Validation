# SmartTest-AI

Prototype multi-agent de génération et de validation de tests Python. La version actuelle utilise le projet local `checkout` comme premier benchmark reproductible.

## État du support générique

Un moteur de découverte de projet est disponible : il repère les fichiers source, tests, configurations, gestionnaires de paquets, langages et quelques frameworks. Lancer l'inspection sans modifier le projet :

```powershell
python platform_cli.py inspect chemin\vers\projet
python platform_cli.py inspect chemin\vers\projet --output report.json
```

L'API d'adaptateur commune se trouve dans `adapters/`. Python est l'unique adaptateur d'exécution implémenté; JavaScript/TypeScript et Java sont détectés à titre informatif et ne sont pas déclarés supportés. `python main.py` lance le benchmark `checkout` avec le même workflow collaboratif générique; `platform_cli.py` et Streamlit acceptent d'autres entrées Python.

## Workflow générique Python

Un pipeline générique (LangGraph, boucle bornée, Ollama, copie temporaire et Docker hors réseau) est maintenant disponible pour les dossiers, ZIP et dépôts Git HTTPS/SSH :

```powershell
python platform_cli.py run .\chemin\vers\projet --iterations 2
python platform_cli.py run .\projet.zip --model qwen2.5-coder:7b
python platform_cli.py run https://github.com/organisation/projet.git
python platform_cli.py run .\chemin\vers\projet --mutation-testing --max-mutants 20
```

Sans option supplémentaire, SmartTest-AI construit une image Docker Python propre au projet. Il lit les fichiers `requirements*.txt`, les dépendances standard de `pyproject.toml` et les imports applicatifs manquants; l'image est mise en cache à partir de cette liste. L'installation se fait pendant le build avec l'utilisateur non privilégié `tester`. Le build reçoit uniquement les manifests de dépendances détectés ou générés, pas le dépôt complet. Un gestionnaire ou une dépendance locale non reconnu peut encore demander une adaptation explicite. `--docker-image IMAGE` reste disponible pour fournir une image préconstruite.

Les résultats, tests générés et journaux vont dans `experiments/projects/<projet>/<run_id>/`. Le rapport expose un statut explicite : `ACCEPTED` (exécution réussie, score combiné au seuil, score sémantique au moins 50/100 et autres critères satisfaits), `REJECTED` (revue sémantique présente mais critères non satisfaits), `PARTIAL` (évaluation incomplète, par exemple revue sémantique indisponible), `ERROR` ou `TIMEOUT`. Le score du critique combine une revue sémantique Ollama avec des éléments déterministes AST et pytest; une heuristique d'exécution élevée ne peut pas compenser à elle seule un score sémantique faible. Si Ollama est indisponible, le run ne peut pas être accepté. Docker fournit une isolation utile, sans constituer une garantie contre les vulnérabilités du noyau ou du daemon. Les dépendances d'un projet peuvent exécuter du code lors de leur installation; l'image de test reste dédiée au projet et les tests eux-mêmes s'exécutent hors réseau dans le conteneur contraint.

Le graphe réanalyse la couverture après chaque exécution, envoie les erreurs de pytest au critique même lorsqu'aucun test n'a été collecté, puis transmet ses cibles de réparation au générateur pour un nombre borné de cycles (--repair-attempts, valeur par défaut 2). Les problèmes sémantiques ne sont fermés qu’après un nouveau passage du critique sans cette alerte et un test passé. Les prompts réels, les handoffs d'agents et l'historique des itérations sont conservés dans le run. Voir [docs/AGENT_COLLABORATION.md](docs/AGENT_COLLABORATION.md) pour les rôles, contrats structurés et limites d'évaluation.

Le rapport de cette validation, les traces Ollama/Docker réelles et les points encore ouverts sont consignés dans [docs/VALIDATION_REPORT_2026-11-25.md](docs/VALIDATION_REPORT_2026-11-25.md).

`--mutation-testing` lance jusqu'à 20 mutations AST sur des copies isolées du projet; `--max-mutants` ajuste cette borne. Il nécessite une suite de référence propre et multiplie les exécutions Docker. Les mutants survivants sont inclus dans les preuves envoyées au critique. Cette option ne constitue pas un outil de comparaison baseline / Single-Agent / Multi-Agent; cette comparaison contrôlée reste à implémenter.

Pour forcer une image personnalisée, fournis son nom à la CLI :

```powershell
python platform_cli.py run .\chemin\vers\projet --docker-image mon-runner:latest
```

L'interface suit le cycle de vie réel : préparation de l'image, tests de référence, analyse, génération, validation Docker et critique, avec durée de l'étape active, numéro d'itération et erreurs associées. Un long appel Ollama reste identifié comme génération en cours.

Pour recalculer la décision après mise à jour des règles du critique, sans rappeler le modèle ni réexécuter les tests : `python -m experiments.review_project_run --run-dir experiments/projects/<projet>/<run_id>`. Cette commande écrit `critic_result_v2.json` sans modifier le rapport d'origine; ajoute `--response-file <fichier>` si la réponse brute a été conservée sous un autre nom.

Projets de démonstration indépendants : `demos/python_functions`, `demos/python_modules`, `demos/flask_api`, `demos/low_coverage` et `demos/edge_cases`.

Interface locale (dépendance facultative) :

```powershell
python -m pip install -r requirements-ui.txt
streamlit run ui/app.py
```

L'interface prend un chemin local, un dossier sélectionné, une archive ZIP ou une URL Git, permet de choisir Ollama, le nombre d'itérations, les délais Docker/Ollama et le seuil de pertinence, puis affiche les résultats et rapports. Le délai Docker s'applique aux tests; le délai Ollama s'applique séparément à chaque génération/revue. Le conteneur est conservé brièvement après la commande pour exporter les rapports depuis un tmpfs de 256 MiB, puis supprimé explicitement (y compris après timeout). Seuls JUnit XML, coverage JSON, `.coverage` et un journal borné sont lus avec une liste de fichiers autorisés et copiés vers le run. La découverte signale aussi les lockfiles et gestionnaires courants (uv, Poetry, Pipenv, PDM et Conda); leur présence n'implique pas que leur résolution complète soit prise en charge par l'image automatique.

## SWE-bench Lite

L'adaptateur télécharge/filtre le split officiel sans exporter les champs `patch` et `test_patch` vers les prompts. Il distingue la recherche de génération de tests sur la révision de base de la résolution officielle de patchs : seul l'outil upstream peut produire la métrique « resolved ». Le mode officiel nécessite WSL2/Linux, Docker et la dépendance `swebench`.

```powershell
python -m pip install -r requirements-swebench.txt
python -m experiments.swebench prepare --limit 1 --seed 42
python -m experiments.swebench run-tests --instance-id sympy__sympy-20590 --iterations 1
```

Pour une vraie évaluation officielle de patchs (format JSONL `instance_id`, `model_name_or_path`, `model_patch`), dans WSL2/Linux :

```bash
python -m experiments.swebench official-eval --predictions predictions.jsonl --instance-id sympy__sympy-20590 --workers 1
```

## Prérequis

- Python et dépendances de `requirements.txt`
- Docker Desktop démarré
- Ollama disponible à l’adresse configurée dans `.env` pour le mode multi-agent
- Image Docker construite par `experiments/run_baseline.py` ou par `docker build -t smarttest-runner:latest -f sandbox/runner/Dockerfile .`

### Installation et lancement sous Windows PowerShell

Depuis la racine du dépôt :

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-ui.txt
ollama pull qwen2.5-coder:7b
docker version
python platform_cli.py inspect .
python -m streamlit run ui/app.py
```

Dans une seconde fenêtre PowerShell, inspecter puis exécuter un nouveau dépôt GitHub public :

```powershell
python platform_cli.py inspect https://github.com/organisation/projet
python platform_cli.py run https://github.com/organisation/projet.git --model qwen2.5-coder:7b --iterations 2 --timeout 120 --llm-timeout 600 --min-quality 70
```

Pour un dépôt privé, configure les identifiants Git dans l’environnement de la session avant le lancement; ne place pas de jeton dans l’URL. Les projets s’exécutent dans Docker. L’auto-installation de dépendances couvre les manifests `requirements*.txt`, les dépendances courantes de `pyproject.toml` et les imports tiers détectables; Pipenv, Conda, dépendances natives et projets installables localement peuvent nécessiter une image préparée et transmise avec `--docker-image`.

Le moteur LLM accepte Ollama ou un endpoint distant compatible OpenAI Chat Completions. Desktop configure le fournisseur dans **Settings → Fournisseur LLM** et garde la clé dans le coffre d’identifiants du système; les profils par agent peuvent remplacer séparément le fournisseur, le modèle et les paramètres. La comparaison contrôlée local/distant et les étapes SWE-bench sont décrites dans [le protocole de comparaison fournisseur](experiments/reports/provider-comparison-protocol-20261209.md). Les endpoints distants doivent supporter `response_format` JSON Schema strict pour les sorties structurées.

## Comparer baseline et multi-agent

1. Baseline : tests écrits à la main, sans appel au LLM.

   ```powershell
   python -m experiments.run_baseline
   ```

2. Multi-agent : plan ciblé, génération/correction itérative, validation Docker et critique.

   ```powershell
   python main.py
   ```

Chaque commande crée un identifiant unique et stocke ses résultats dans `experiments/checkout/<run_id>/`. Une expérience contient `metadata.json`, `benchmark_results.json`, `report.md`, les rapports de couverture et les journaux. Les résultats des exécutions restent séparés.

3. Synthèse CSV et Markdown de tous les runs disponibles :

   ```powershell
   python -m experiments.compare
   ```

   Les fichiers `experiments/comparison.csv` et `experiments/comparison.md` sont régénérables à partir des résultats individuels.

4. Mutation testing sur le dernier run multi-agent réussi, comparé aux seuls tests écrits à la main :

   ```powershell
   python -m experiments.run_mutation
   ```

   `mutmut` s'exécute dans un conteneur Linux, car son exécution native Windows n'est pas prise en charge. Le rapport se trouve dans `experiments/checkout/<run_id>/mutation_report.md`; les résultats bruts et journaux restent dans le même dossier. Le premier lancement construit une image Docker et nécessite l'accès réseau pour installer `mutmut`.

5. HumanEval sur trois tâches sélectionnées de façon reproductible :

   ```powershell
   python -m experiments.humaneval --limit 3 --seed 42
   ```

   Le premier lancement télécharge le jeu officiel dans `datasets/humaneval/`. Les rapports individuels et de synthèse sont écrits sous `experiments/humaneval/<run_id>/`. Le protocole mesure l'effet des tests générés sur la solution de référence; il ne calcule pas le pass@k officiel de génération de solutions. Pour valider le téléchargement et Docker sans appeler Ollama : `python -m experiments.humaneval --limit 1 --baseline-only`.

   Les anciens scripts restent disponibles pour reproduire leurs expériences historiques; leur champ `multiagent` correspond à la génération directe et n'exécute pas le graphe complet. Le protocole comparatif unifié décrit ci-dessous utilise les trois stratégies réellement distinctes.

6. MBPP sur le split de test officiel (IDs 11–510) :

   ```powershell
   python -m experiments.mbpp --limit 3 --seed 42
   ```

   Le premier lancement télécharge le jeu sanitized officiel dans `datasets/mbpp/`. Chaque run conserve le hash du jeu, les IDs choisis, les réponses du générateur et du critique, les tests, les résultats pytest, la couverture et un rapport sous `experiments/mbpp/<run_id>/`. Le Critique-Pertinence Ollama évalue la pertinence, les valeurs attendues, le domaine et la diversité; son rapport inclut aussi les échecs pytest et les imports manquants détectés par AST. Le score combiné pondère la revue sémantique à 70 % et le taux de réussite pytest à 30 %. Cela ajoute un appel Ollama par tâche, limité à 120 secondes au total et 256 tokens; en cas d'échec, les constats pytest/AST et le score heuristique sont conservés. `--critic-mode heuristic` désactive ce second appel et conserve l’ancien score déterministe. Pour valider le jeu de données et Docker sans appeler Ollama : `python -m experiments.mbpp --limit 1 --baseline-only`.

   Pour analyser les artefacts déjà sauvegardés sans régénérer ni réexécuter les suites : `python -m experiments.review_mbpp --run-id <run_id> --task-id <id>`. Le mode par défaut produit les constats déterministes AST/pytest sans Ollama. Ajoute `--critic-mode llm` pour la revue sémantique v2. Les résultats sont écrits dans des fichiers `critic_result_<version>.json` et `critic_response_<version>.txt`; le score historique reste inchangé.

7. Protocole comparatif unifié HumanEval, MBPP et SWE-bench :

   ```powershell
   python -m experiments.run_benchmarks --benchmarks all --limit 1 --seed 42 --model qwen2.5-coder:7b --iterations 2 --llm-budget 6 --generation-tokens 600 --output-dir E:\SmartTest-AI\benchmark-pipeline
   ```

   Ce lanceur compare sur les mêmes IDs la suite de référence, la génération directe d'un seul appel et le graphe LangGraph Analyste → Générateur → Exécuteur → Critique avec réparations bornées. Les rapports JSON/Markdown conservent l'empreinte des datasets, les configurations, les tâches terminées, les couvertures lignes/branches, les mutations, la détection de défaut, la pertinence, les faux diagnostics, les appels/tokens Ollama et la durée. Une interruption se reprend avec `--run-id <id>`; les tâches/stratégies déjà enregistrées ne sont pas rejouées.

   Le pilote utilise une instance par benchmark par défaut. Pour limiter l'essai à une tâche HumanEval ou MBPP connue : `--benchmarks humaneval --task-id HumanEval/61` ou `--benchmarks mbpp --task-id 455`. Pour un diagnostic sans LLM : ajoute `--baseline-only`. Pour SWE-bench, `--swe-environment auto` (par défaut) préfère l'image officielle propre à l'instance et y ajoute le runner SmartTest; si elle ne peut pas être préparée, le pipeline consigne l'erreur officielle puis essaie une image construite à partir des dépendances Python et système du projet.

   `--suite-profile official` conserve l'intégralité de la suite publique. `--suite-profile partial` sépare déterministement les assertions en une suite visible (utilisée par les agents) et une suite d'évaluation réservée, exécutée séparément après chaque candidat. Le protocole n'expose jamais le holdout au prompt ou à l'état agentique. Avant un pilote, `python -m experiments.coverage_pilot --benchmark mbpp --scan-limit 16 --select-limit 4 --seed 42 --output E:\SmartTest-AI\benchmark-pipeline\coverage-screen` mesure la couverture initiale et sélectionne seulement les instances passées avec des lacunes mesurables.

   Les profils par agent peuvent être fournis avec `--agent-config experiments/configs/pilot-qwen25-3b.json` ou via `state.agent_profiles`. Les rôles configurables sont `analyst`, `analyst_repair`, `generator`, `generator_repair`, `critic` et `critic_json_repair`; chaque profil accepte `model`, `timeout_seconds`, `num_ctx`, `num_thread`, `keep_alive`, `max_output_tokens`, `max_prompt_chars`, les limites de contexte et `prompt_suffix`/`prompt_file`. Les variables d'environnement `SMARTTEST_AGENT_<ROLE>_<FIELD>` fournissent le même réglage (par exemple `SMARTTEST_AGENT_CRITIC_MAX_OUTPUT_TOKENS=320`). Les réparations JSON Analyste/Critique sont désactivées par défaut; `SMARTTEST_ANALYST_JSON_REPAIR=1` et `SMARTTEST_CRITIC_JSON_REPAIR=1` les réactivent explicitement. Une réponse invalide retombe sur les constats et plans déterministes sans appel de réparation redondant.

   Pour SWE-bench, les agents ne reçoivent que le ticket et le checkout au `base_commit`. Le correctif officiel est appliqué uniquement à une copie d'évaluation distincte; le même candidat est exécuté sur le code défectueux et corrigé. Un test qui échoue par assertion sur la base et passe après le correctif compte comme détection réussie. Le `test_patch` officiel n'est jamais fourni aux agents ni utilisé comme test généré. Les résultats produits sont des mesures adaptées à la génération de tests; ils ne sont pas les scores officiels pass@k de HumanEval, MBPP ou de résolution SWE-bench. L'évaluation officielle SWE-bench mesure la résolution de tickets par patch et reste séparée.

## Métriques

- Couverture des lignes et des branches avant/après, mesurées par coverage.py avec la même configuration.
- Delta de couverture en points de pourcentage.
- Résumé pytest et durée de l’exécution Docker.
- Nombre de tests générés et analyse du critique quand disponible.

La couverture mesure l’exécution du code, pas la capacité des tests à détecter une faute. Le rapport garde donc cette limite explicite. Les comparaisons futures devront garder le même commit, les mêmes versions et la même configuration, et les essais du LLM devraient être répétés pour mesurer la variabilité.

## Benchmarks

Le format de run est organisé par benchmark : `experiments/<benchmark>/<run_id>/`. Checkout, HumanEval et MBPP ont des parcours d'évaluation de génération de tests. SWE-bench Lite dispose d'un adaptateur de préparation et d'essai de génération de tests, ainsi qu'un appel au harness officiel pour les patchs. Ces deux protocoles sont rapportés séparément; les métriques HumanEval/MBPP ne sont pas assimilées à SWE-bench.
