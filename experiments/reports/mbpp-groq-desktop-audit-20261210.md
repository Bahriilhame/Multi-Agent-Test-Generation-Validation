# Audit des trois runs MBPP Desktop · Groq / GPT-OSS-120B

Dérivé en lecture seule depuis les répertoires d’artefacts indiqués. Metric version 2.0 : couverture lignes = statements exécutés; branches séparées; combined Coverage.py conservée séparément. Mutation globale et incrémentale ont leurs dénominateurs distincts. Les artefacts originaux n’ont pas été réécrits.

## Résultats recalculés

| MBPP | Stratégie | État d’exécution | Verdict Critique commun | Technique / sémantique / global | Tests générés passés/échoués | Couverture lignes / branches / combinée | Mutation globale k/n · incrémentale k/n (score) | Holdout officiel passés/total | Appels (rapport) | Tokens entrée/sortie | Retries / attente quota | Durée totale s |
|---:|---|---|---|---|---:|---|---|---:|---:|---:|---:|---:|
| 16 | reference | passed | n/a | n/a / n/a / n/a | 1/0 | 83.33333333333333 / 50.0 / 75.0 | 1/2 (50.0%) · n/a | 1/1 | 0 | 0/0 | None / None | 11.279 |
| 16 | direct | passed | accepted | 100.0 / 92.0 / 98.0 | 5/0 | 100.0 / 100.0 / 100.0 | 2/2 (100.0%) · 1/1 (100.0%) | 1/1 | 2 | 2931/1934 | 0 / 0.0 | 53.06 |
| 16 | multiagent | ACCEPTED | accepted | 100.0 / 72.0 / 93.0 | 2/0 | 100.0 / 100.0 / 100.0 | 2/2 (100.0%) · 1/1 (100.0%) | 1/1 | 3 | 7881/2733 | 1 / 3.0 | 37.572 |
| 453 | reference | passed | n/a | n/a / n/a / n/a | 1/0 | 90.0 / 80.0 / 86.66666666666667 | 3/3 (100.0%) · n/a | 1/1 | 0 | 0/0 | None / None | 13.95 |
| 453 | direct | error | n/a | n/a / n/a / n/a | n/a/n/a | n/a / n/a / n/a | None/None (None%) · n/a | 0/0 | 0 (≥1 inféré; télémétrie absente) | None/None | None / None | 5.316 |
| 453 | multiagent | UNCERTAIN | uncertain | 100.0 / n/a / n/a | 2/0 | 100.0 / 100.0 / 100.0 | 3/3 (100.0%) · n/a | 1/1 | 4 | 8694/3816 | 3 / 38.0 | 87.955 |
| 117 | reference | passed | n/a | n/a / n/a / n/a | 1/0 | 90.0 / 83.33333333333333 / 87.5 | 1/1 (100.0%) · n/a | 1/1 | 0 | 0/0 | None / None | 6.655 |
| 117 | direct | failed | not_accepted | 49.0 / 91.0 / 59.5 | 5/1 | 100.0 / 100.0 / 100.0 | None/None (None%) · n/a | 1/1 | 2 | 3311/2388 | 0 / 0.0 | 10.168 |
| 117 | multiagent | ACCEPTED | uncertain | 100.0 / n/a / n/a | 4/0 | 100.0 / 100.0 / 100.0 | 1/1 (100.0%) · n/a | 1/1 | 7 | 16471/7259 | 7 / 91.0 | 169.131 |

## Causes et interprétation

### MBPP/16

Les trois stratégies ont un résultat exécutable. La référence est à 83,33 % statements et 50 % branches; Coverage.py `percent_covered=75 %` est le ratio combiné, pas la couverture lignes. Direct et multi-agent atteignent 100 % statements/branches. Le Critique commun a évalué les deux candidats : direct 98 global (technique 100, sémantique 92), multi-agent 93 (technique 100, sémantique 72), tous deux acceptés au seuil configuré. Le multi-agent a produit deux tests unitaires valides; la suite directe en a cinq, plus variés. Les deux n’ont détecté qu’un mutant incrémental supplémentaire sur un dénominateur de 1; ce n’est pas un score général de mutation.

### MBPP/453

Le run direct a été classé `error` avec `Erreur syntaxique ... expected '(' ... line 9`. Son code de réponse et sa télémétrie d’appel ne sont pas archivés dans ce run (llm_calls=0 dans task_results); le prompt est conservé. La cause syntaxique exacte dans le texte généré ne peut donc pas être vérifiée a posteriori. Le correctif code ajouté archive maintenant la réponse brute et l’appel avant la validation syntaxique, sans ajouter de réparation à la stratégie directe.
Le multi-agent passe 2 tests et couvre les 20/20 statements et 10/10 branches. Son score interne composite est 92,25 (heuristique/technique 100, sémantique 69), sous le minimum sémantique de 70; il propose des tests pour 0, négatifs et 60 avec des valeurs attendues non démontrées par le contrat ou les preuves fournies. Le validateur marque donc la pertinence incertaine et ne route pas de cible de réparation. Le Critique commun échoue avant l’évaluation sémantique : Groq HTTP 400 `json_validate_failed`, avec deux retries/attentes consignés (38 s au total). Le `100` de l’objet commun est technique/heuristique uniquement; aucun score global comparable n’existe.

### MBPP/117

La génération directe fournit six tests : cinq passent, `test_special_float_strings` échoue parce que la fonction renvoie la chaîne `NaN` et `math.isnan()` reçoit un `str`. Le comportement de la source `isalpha()` préserve les chaînes alphabétiques; l’exigence que `NaN`/`inf` deviennent des floats n’est pas établie par le contrat visible. Le Critique commun donne technique 49, sémantique 91 et global 59,5, rejeté à cause de l’échec d’exécution; 100 % de couverture ne compense pas un test défaillant.
Le multi-agent a rejeté sa première proposition (score interne composite 93,75, heuristique/technique 100, sémantique 75) après que le Critique a classé comme défaut majeur du code l’appel `.isalpha()` sur non-chaînes, sans contrat d’entrée prouvant que les non-chaînes sont valides; il a aussi classé l’entrée invalide et la liste vide en incertitudes. Il a pourtant fourni des feedbacks de réparation génériques sans `repair_targets`, et l’historique confirme `repair_attempt=0`. L’itération 2 est `COVERAGE_IMPROVEMENT`, pas réparation : la couverture était déjà 100 %, aucune cible n’est déclarée et les deux nouveaux cas alpha doublonnent fonctionnellement les deux premiers. Le score interne monte à 95,25 (sémantique 81), mais ce n’est pas une preuve de gain de couverture ni de réparation. L’évaluateur commun est ensuite limité par HTTP 429 TPM (limite 8000, requête demandant 4676 tokens), après 2 retries/27 s d’attente; technique 100 disponible, sémantique et global indisponibles, verdict `uncertain`. Le statut interne `ACCEPTED` ne doit pas être confondu avec ce verdict commun incertain.

## Comparabilité, suites et ressources

Les manifests partagent modèle, instance officielle, seed 42, suite MBPP partielle (2 checks visibles / 1 réservé), seuil 70, images/configurations consignées et profils d’agents. Les appels réels indiquent 2048 tokens effectifs pour Analyste/Générateur/Critique, malgré le champ global `generation_token_budget=750`; les profils par rôle (2048) ont priorité sur cette valeur de repli. `analyst_repair=250` et `critic_json_repair=250` figurent dans le manifeste mais ne sont pas appelés dans ces traces. Les trois stratégies partagent la partition de tests (hashes de suite identiques par instance). Le holdout est un fragment public, pas un oracle privé; l’audit d’exposition n’a vérifié que les chaînes exactes et ne peut exclure la fuite sémantique ou le pré-entraînement.
Les résultats de qualité commune sont comparables uniquement lorsque les deux candidats ont produit des tests exécutables et que l’évaluateur commun a répondu : MBPP/16 oui; MBPP/117 multi-agent non; MBPP/453 aucun candidat direct exécutable et le Critique commun multi-agent indisponible. Il n’existe donc pas de comparaison commune complète sur les trois tâches. Les échecs restent des données, pas des exclusions masquées.

## Métriques corrigées et limites de recalcul

Le rapport JSON voisin recalcule les valeurs par stratégie à partir des `execution-result.json`, des `coverage.json` inclus, des rapports de mutation, historiques, évaluations et sorties holdout. Les huit exécutions holdout disponibles affichent 1/1 contrôle officiel passé pour les candidats exécutables; les autres rapports montrent la suite candidate séparément. Mutation MBPP/453 multi-agent = global 3/3 mais incrémental 0/0 (les 3 mutants étaient déjà tués par la suite visible); MBPP/117 multi-agent = global 1/1 mais incrémental 0/0. Dans les deux cas, afficher 100 % comme apport incrémental serait faux.
Les appels common-evaluator ayant échoué à cause du quota/schéma ont une entrée d’erreur mais pas de tokens mesurés; les tokens globaux consignés pour 453/117 couvrent seulement les appels pipeline réussis. Ils ne représentent donc pas la consommation complète. Les scores et couvertures des tests exécutés sont recalculables depuis les artefacts. Pour MBPP/453 direct, l’absence du corps brut et du fichier `llm_calls.json` empêche de vérifier le détail syntaxique, les tokens, le finish_reason et la durée fournisseur; seule l’erreur de validation enregistrée et la durée totale subsistent. Les appels common-evaluator 453/117 ont conservé les erreurs et le nombre de retries mais aucun usage de tokens réponse; ces tokens ne sont pas reconstructibles sans re-exécution. Aucun run n’a été relancé pour cet audit.

## Fichiers de preuve consultés

`manifest.json`, `task_results.json`, `report.json`, `iteration_history.json`, `problem_ledger.json`, réponses et prompts Critique/Analyste, `llm_calls.json`, `evaluation.json`, `coverage.json`, `execution-result.json`, `pytest-docker.txt`, `mutation_results.json` et résultats `evaluator_holdout` sous chaque dossier de run. Les répertoires d’origine restent inchangés.
