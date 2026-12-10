# Configuration LLM et comparaison contrôlée

Ce protocole utilise le corpus pilote gelé du rapport `finalization-20261209.md` : MBPP 16, 453, 117 et HumanEval 127, 124, 130. Il ne transforme pas les métriques adaptées en scores officiels HumanEval, MBPP ou SWE-bench.

## Contrat et équité

- `provider-local.json` et `provider-remote-template.json` définissent les mêmes rôles, températures, budgets de tokens, délais et candidats de stratégies. Remplacer `replace-with-model-id` par l'identifiant réellement disponible auprès du fournisseur distant.
- Garder `--seed 42`, `--suite-profile partial`, les mêmes IDs, `--iterations 2`, `--llm-budget 6`, `--generation-tokens 600`, `--timeout 120`, `--min-quality 70`, la même image Docker et `--strategies reference direct multiagent`.
- HumanEval/MBPP utilisent le même évaluateur Critique-Pertinence post-hoc et les mêmes seuils sur les candidats direct et multi-agent. Le score de cet évaluateur n'est jamais remplacé par le Critique interne de l'orchestrateur : le multi-agent peut donc consommer davantage d'appels, qui doivent rester comptabilisés comme coût de la méthode. Cette séparation est nécessaire pour une comparaison équitable.
- Pour isoler l'effet du fournisseur, il faut utiliser le même modèle effectivement servi par les deux endpoints. Si les modèles diffèrent, le résultat compare le couple fournisseur-modèle et ne permet pas d'attribuer le gain à l'architecture ou au fournisseur seul.
- Le profil `partial` partage une partie de la suite publique officielle entre tests visibles et holdout évaluateur. Ce holdout reste non privé et ne constitue pas une mesure officielle.

## Exécutions locales et distantes

Depuis PowerShell, à la racine du dépôt, après vérification que les dépendances des benchmarks et l'image `smarttest-runner:latest` sont disponibles :

```powershell
$common = @('--suite-profile','partial','--seed','42','--iterations','2','--llm-budget','6','--generation-tokens','600','--timeout','120','--min-quality','70','--strategies','reference','direct','multiagent')
$mbpp = @('--benchmarks','mbpp','--task-id','16','--task-id','453','--task-id','117')
$he = @('--benchmarks','humaneval','--task-id','HumanEval/127','--task-id','HumanEval/124','--task-id','HumanEval/130')

python experiments/benchmark_pipeline.py @mbpp @common --model qwen2.5-coder:7b --agent-config experiments/configs/provider-local.json --output-dir E:\SmartTest-AI\benchmark-pipeline\provider-local-20261209
python experiments/benchmark_pipeline.py @he @common --model qwen2.5-coder:7b --agent-config experiments/configs/provider-local.json --output-dir E:\SmartTest-AI\benchmark-pipeline\provider-local-20261209
```

Pour préparer une comparaison distante, copier `provider-remote-template.json` vers un fichier local non versionné, remplacer toutes les valeurs `replace-with-model-id`, puis saisir la clé dans la session PowerShell (elle n'est pas enregistrée dans le fichier de profil) :

```powershell
$env:SMARTTEST_EXPERIMENT_API_KEY = Read-Host 'Clé API pour cette session'
python experiments/benchmark_pipeline.py @mbpp @common --model replace-with-model-id --agent-config experiments/configs/provider-remote.json --output-dir E:\SmartTest-AI\benchmark-pipeline\provider-remote-20261209
python experiments/benchmark_pipeline.py @he @common --model replace-with-model-id --agent-config experiments/configs/provider-remote.json --output-dir E:\SmartTest-AI\benchmark-pipeline\provider-remote-20261209
Remove-Item Env:\SMARTTEST_EXPERIMENT_API_KEY
```

Le protocole écrit un `manifest.json`, les prompts, les réponses, `task_results.json` et un rapport Markdown. Ne pas réutiliser un dossier de résultats existant pour un autre fournisseur : le dossier de sortie doit rester propre à cette configuration. Conserver les anciens dossiers sans les modifier. Si le jeu de données expose les IDs sous une forme différente, utiliser la valeur exacte montrée par `python -c "from experiments.benchmark_pipeline import _load; print([x['task_id'] for x in _load('humaneval')[0] if str(x['task_id']).endswith(('127','124','130'))])"`.

## SWE-bench après rétablissement de Docker

Ces vérifications sont en lecture seule et ne nettoient pas le stockage Docker :

```powershell
docker info
docker system df
Get-PSDrive C,E
```

Ne démarrer SWE-bench que lorsque Docker répond sans erreur de snapshot et que la place nécessaire au cache de ses images officielles est disponible. Installer d'abord son adaptateur optionnel, puis commencer par une instance avant d'étendre le corpus :

```powershell
python -m pip install -r requirements-swebench.txt
python experiments/benchmark_pipeline.py --benchmarks swebench --task-id sympy__sympy-20590 --swe-split test --swe-environment official --suite-profile official --seed 42 --iterations 2 --llm-budget 6 --generation-tokens 600 --timeout 120 --min-quality 70 --strategies reference direct multiagent --model qwen2.5-coder:7b --agent-config experiments/configs/provider-local.json --output-dir E:\SmartTest-AI\benchmark-pipeline\swebench-official-pilot
```

Ce protocole compare la suite officielle visible, le générateur direct et le graphe complet. Les tests générés sont observés sur le commit bogué puis corrigé par l'oracle privé ; le patch de référence n'est pas injecté dans le prompt. Les métriques adaptées ne sont pas le score officiel SWE-bench.

## Parcours Desktop à valider manuellement

1. Installer les dépendances mises à jour avec `python -m pip install -r requirements.txt -r requirements-ui.txt` et `cd desktop; npm install`.
2. Lancer l'application avec `cd desktop; npm start`. Electron démarre le backend local sur `127.0.0.1:8765` et ouvre la fenêtre Desktop.
3. Dans **Settings → Fournisseur LLM**, vérifier le fournisseur, le modèle, l'URL, la température, Top P, les budgets et le délai. Utiliser **Tester la connexion** ; cela interroge seulement l'endpoint de modèles, sans génération.
4. Pour une API distante, saisir la clé dans **Clé API · coffre OS**, l'enregistrer, vérifier le badge configuré, puis fermer et relancer l'application. Le champ doit être vide au retour ; la clé est dans Windows Credential Manager. Tester aussi sa suppression.
5. Vérifier les profils individuels Analyste, Générateur, Exécuteur et Critique (un réglage provider/model par rôle dans le JSON) sans lancer le workflow avant d'être prêt.
6. Choisir un petit projet Python déjà testé, lancer une itération, puis examiner le plan, les événements, les preuves pytest, la critique, l'historique, les décisions HITL, la validation groupée et Apply. Cette exécution est volontairement à lancer par l'utilisateur ; les changements de fournisseur ne sont pas déclarés validés de bout en bout par les tests unitaires seuls.

