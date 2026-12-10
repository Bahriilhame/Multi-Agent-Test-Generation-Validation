# SmartTest-AI — finalisation expérimentale

Date : 9 décembre 2026  
Périmètre : stabilisation du Critique, pilote MBPP/HumanEval, ablations contrôlées, vérification Desktop.

## Synthèse

Le pilote confirme une valeur d’exécution réelle du pipeline multi-agent, en particulier sur MBPP/16 : deux tests générés passent, la couverture passe de 75 % lignes / 50 % branches à 100 % / 100 %, les contrôles réservés passent et les trois mutants échantillonnés sont tués. Cette preuve doit toutefois être séparée de l’acceptation sémantique : les réponses Critique enregistrées sur MBPP/16 disent `score=18` alors que leurs dimensions totalisent 100. Le validateur précédent remplaçait le score déclaré par la somme et a donc pu afficher `ACCEPTED` à tort.

Le moteur échoue désormais fermé sur cette contradiction : le score dimensionnel est conservé pour audit, mais le Critique devient `UNCERTAIN` et ne peut pas soutenir un Accept automatique. Les artefacts historiques n’ont pas été réécrits. Selon cette relecture stricte, aucun candidat du pilote de six tâches n’a une acceptation sémantique valide : certaines évaluations ont expiré, d’autres ont été ignorées après échec Pytest, et la seule réponse commune MBPP/16 est arithmétiquement incohérente.

## Corrections de stabilisation

- Le schéma JSON natif d’Ollama et la validation locale continuaient à contrôler la forme et l’ancrage, mais ne pouvaient pas exprimer la contrainte arithmétique `score = somme(dimensions)`. Le Critique marque maintenant cette incohérence comme incertitude, conserve `critic_reported_score` et `semantic_score_consistent`, et bloque l’acceptation automatique. Le prompt exige déjà explicitement cette somme ; la validation locale reste l’autorité.
- LangGraph supprimait silencieusement `tool_first_enabled` et `min_semantic_score`, car ces champs n’étaient pas déclarés dans `TestingState`. Ils sont maintenant inclus dans [graph/state.py](../../graph/state.py), et une régression vérifie leur présence. Le seuil configuré est transmis par le benchmark et par le lanceur Desktop, et le Critique interne utilise le même seuil que l’évaluateur commun.
- Les délais muraux ajoutaient 10 à 30 secondes aux délais des profils. Analyste, Générateur, réparateurs et Critique respectent maintenant le délai mural configuré pour leur rôle ; les appels plus lents basculent sur les preuves déterministes et un état incertain.
- Les profils indépendants par agent restent disponibles dans le benchmark et Desktop. Le panneau Settings conserve les profils JSON, le backend les valide et les persiste, et AI Workflow affiche les réglages actifs. Les événements, traces, réparations, problèmes et résultats persistants restent inchangés.

## Protocole du pilote figé

Configuration : [frozen-pilot-20261209.json](../configs/frozen-pilot-20261209.json), profils 3B : [pilot-qwen25-3b.json](../configs/pilot-qwen25-3b.json). Six identifiants officiels ont été exécutés : MBPP/16, 453, 117 et HumanEval/127, 124, 130. La configuration utilise Qwen2.5-Coder 3B, `smarttest-runner:latest`, graine 42, deux itérations, budget LLM 4, 350 jetons de génération, seuil 70 et profil de tests partiel.

Les mêmes suites partielles agent-visibles ont été employées pour la référence, la génération LLM directe et le multi-agent. Tous les candidats générés sont ensuite présentés au même Critique-Pertinence commun, avec le même schéma, le même validateur et le seuil 70. Ce protocole mesure la génération de tests ; il ne constitue ni le pass@k officiel d’HumanEval/MBPP ni le score officiel de résolution SWE-bench.

### Validité du holdout

Le découpage est déterministe avec la graine 42. Les assertions réservées sont écrites dans les arbres d’évaluation, séparés des projets et prompts remis aux agents. Les rapports enregistrent le hash de la suite visible et celui du holdout ; le champ `agent_visible` est faux. Le contrôle exact des assertions réservées dans les prompts n’a trouvé aucun chevauchement.

| Instance | Assertions visibles | Assertions réservées |
|---|---:|---:|
| MBPP/16 | 2 | 1 |
| MBPP/453 | 2 | 1 |
| MBPP/117 | 2 | 1 |
| HumanEval/127 | 4 | 4 |
| HumanEval/124 | 8 | 8 |
| HumanEval/130 | 5 | 5 |

Ce holdout vérifie des assertions de la suite officielle publique ; il n’est ni privé, ni statistiquement indépendant, ni protégé contre la mémorisation préalable par le modèle. Le contrôle de chevauchement est un contrôle de correspondance exacte des prompts, pas une preuve d’indépendance sémantique.

### Résultats agrégés du pilote

Les couvertures et deltas des lignes « direct » et « multi-agent » sont calculés uniquement sur les instances ayant produit une suite exécutable. Les valeurs de couverture ne compensent pas les échecs d’assertions. La mutation est un score sur au plus trois mutants par instance et n’est disponible que pour les cas indiqués.

| Benchmark / stratégie | Tests générés passés | Suites entièrement passantes | Couverture lignes / branches (delta moyen) | Holdout passé | Mutation mesurée | Appels LLM | Jetons entrée / sortie | Durée totale |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| MBPP référence | — | 3/3 suites de référence | 83,06 % / 71,11 % (baseline) | 3/3 | 83,33 % moyen, n=3 | 0 | 0 / 0 | 73,50 s |
| MBPP direct | 1/7 (14,29 %) | 0/2 | 100 % / 100 % (+19,17 / +35,00 pts), n=2 | 0/2 | non mesurée | 3 | 880 / 255 | 324,73 s |
| MBPP multi-agent | 2/2 (100 %) | 1/1 | 100 % / 100 % (+25 / +50 pts), n=1 | 1/1 | incrémentale 100 %, n=1 | 9 | 8 320 / 718 | 1 074,46 s |
| HumanEval référence | — | 3/3 suites de référence | 78,46 % / 69,44 % (baseline) | 3/3 | 66,67 % moyen, n=3 | 0 | 0 / 0 | 62,63 s |
| HumanEval direct | 9/17 (52,94 %) | 0/3 | 85,68 % / 79,17 % (+7,22 / +9,72 pts), n=3 | 0/3 | non mesurée | 6 | 4 593 / 1 269 | 617,24 s |
| HumanEval multi-agent | 5/6 (83,33 %) | 2/3 | 82,91 % / 75,00 % (+4,44 / +5,56 pts), n=3 | 2/3 | incrémentale 50 %, n=1 | 13 | 15 115 / 1 545 | 1 498,93 s |

Sur les six tâches, la référence passe partout. Le candidat direct a généré 10 tests passants et 14 échouants sur les instances exécutées ; une instance MBPP n’a produit aucun candidat. Le multi-agent a généré sept tests passants et un échouant ; il n’a pas produit de suite exploitable sur MBPP/453 et MBPP/117. L’évaluateur commun n’a validé aucun candidat après relecture stricte des contrats JSON.

Faits saillants conservés dans [frozen-mbpp-partial-20261209](E:/SmartTest-AI/benchmark-pipeline/frozen-mbpp-partial-20261209) et [frozen-humaneval-partial-20261209](E:/SmartTest-AI/benchmark-pipeline/frozen-humaneval-partial-20261209) :

- **MBPP/16** : multi-agent 2/2, 100 % lignes et branches, holdout passé, 100 % de mutants incrémentaux tués. Le Critique interne a expiré ; la réponse de l’évaluateur commun déclarait 18 avec des dimensions à 25 chacune. Le rejeu local de cette réponse brute, avec le candidat et les preuves Pytest archivés, retourne `accepted=false`, `assessment_status=uncertain`, `critic_reported_score=18`, `semantic_score=100` et `semantic_score_consistent=false`, sans appel Ollama. Le statut strict est `UNCERTAIN`, pas `ACCEPTED`.
- **MBPP/453** : le générateur a échoué à produire un candidat qui satisfasse la validation déterministe de branche (« aucune entrée littérale n’exerce les valeurs planifiées ») ; l’essai de réparation n’a pas abouti. Les erreurs sont conservées.
- **MBPP/117** : la génération directe a échoué avant la validation ; côté multi-agent, les appels ont expiré et aucun candidat exploitable n’a été retenu.
- **HumanEval/127** : le candidat multi-agent a une assertion erronée (`"YES"` attendu, valeur observée `"NO"` pour l’intersection), correctement détectée par Pytest. La couverture n’a pas progressé.
- **HumanEval/124** : candidat multi-agent 2/2, mais pas de gain de couverture ; une tentative ciblée sur un mutant survivant n’a pas démontré de réparation. Critique sémantique indisponible.
- **HumanEval/130** : candidat multi-agent 2/2 et couverture portée à 100 % lignes / 100 % branches. Le Critique sémantique a expiré ; le holdout a passé.

## Ablations contrôlées sur MBPP/16

Ces essais ne portent que sur une tâche. Les conditions communes sont Qwen 3B, seed 42, suite partielle, seuil 70, Docker identique et candidat de test au hash `920f6564870b…`. Les exécutions et réponses sont conservées dans `E:\SmartTest-AI\benchmark-pipeline\ablation-*`.

| Variante | Facteur modifié | Tests / couverture | Holdout / mutants | Appels totaux | Jetons entrée / sortie | Durée | Résultat après contrôle strict |
|---|---|---|---|---:|---:|---:|---|
| Tool-First activé | référence, budget LLM 4 | 2/2, 100 % / 100 % | réussi / 100 % | 3 (2 pipeline + évaluateur) | 5 871 / 336 | 225,85 s | incertain : score 18 ≠ dimensions 100 |
| Tool-First désactivé | Analyste forcé | 2/2, 100 % / 100 % | réussi / 100 % | 4 (3 pipeline + évaluateur) | 5 869 / 361 | 329,97 s | incertain : score 18 ≠ dimensions 100 |
| Budget LLM 2 | limite 4 → 2 | 2/2, 100 % / 100 % | réussi / 100 % | 3 (2 pipeline + évaluateur) | 5 873 / 336 | 232,40 s | incertain : score 18 ≠ dimensions 100 |
| Générateur Qwen 7B | seul le modèle du Générateur change | aucun candidat : timeout à 120,7 s | non mesurés | 1 | 0 / 0 | 124,78 s | erreur, génération inachevée |

La variante sans Tool-First a consommé un appel Analyste de 90,7 s qui a expiré, puis a utilisé le même plan déterministe et produit le même hash de candidat. Sur cette instance, Tool-First économise cet appel sans perte observable de test, couverture, mutant tué ou holdout. Le budget de 2 appels suffit dans ce cas simple ; aucun des deux budgets n’a déclenché de réparation, donc l’effet d’un budget de réparation plus élevé reste non mesuré.

Les réponses Critique de ces ablations répètent `score=18` pour un total de dimensions de 100. Les rapports originaux mentionnent parfois `ACCEPTED`, mais la relecture conforme au nouveau validateur classe ces évaluations `UNCERTAIN`. La première tentative `ablation-tool-first-off-mbpp16-20261209` est exclue de la comparaison : elle a été lancée avant que l’état LangGraph ne déclare le drapeau, donc elle n’a pas réellement désactivé Tool-First. Son dossier est conservé.

## Desktop, tests et limites opérationnelles

- Les profils par rôle sont intégrés aux réglages Desktop, validés et persistés par le backend ; le workflow affiche les profils actifs. La traçabilité existante des agents, décisions, preuves, réparations, scores et résultats reste disponible.
- Tests exécutés après les dernières corrections : `pytest -q` **182 passed, 1 warning** ; tests backend Desktop **43 passed** ; Vitest **17 passed** ; build production **réussi** (1 591 modules) ; `git diff --check` **réussi**, avec avertissements Git de conversion LF→CRLF uniquement.
- Les tests backend vérifient le parcours HITL et Docker avec appels LLM simulés. Aucun workflow Ollama/Desktop complet supplémentaire n’a été lancé durant cette finalisation. Les essais benchmark ci-dessus sont de vraies exécutions Ollama et Docker.
- SWE-bench n’a pas été repris. `docker run --rm hello-world` fonctionne, mais `docker system df` échoue sur le snapshot containerd manquant `snapshots/1085/fs` ; l’espace disponible indiqué était d’environ 5 Go sur C: et 20 Go sur E:. Aucune donnée Docker n’a été supprimée ni réinitialisée.
- Le protocole ne mesure que six tâches simples, avec un petit échantillon de mutants. Les temps CPU Qwen dominent les runs ; la variante Générateur 7B dépasse son délai sur MBPP/16. Les taux ne démontrent pas la généralisation à l’ensemble des projets.

## Artefacts

- Rapport et manifeste MBPP : `E:\SmartTest-AI\benchmark-pipeline\frozen-mbpp-partial-20261209\`
- Rapport et manifeste HumanEval : `E:\SmartTest-AI\benchmark-pipeline\frozen-humaneval-partial-20261209\`
- Contrôle Tool-First : `E:\SmartTest-AI\benchmark-pipeline\ablation-tool-first-on-mbpp16-v2-20261209\` et `…\ablation-tool-first-off-mbpp16-v2-20261209\`
- Budget et modèle : `E:\SmartTest-AI\benchmark-pipeline\ablation-budget-2-mbpp16-20261209\` et `…\ablation-generator-7b-mbpp16-20261209\`
- Configuration contrôlée du modèle Générateur : [pilot-qwen25-7b-generator-controlled.json](../configs/pilot-qwen25-7b-generator-controlled.json)

## Conclusion

Le projet dispose maintenant d’un Critique plus sûr : les preuves déterministes survivent aux erreurs LLM, les seuils et options atteignent réellement les nœuds LangGraph, et un score contradictoire ne peut plus provoquer une acceptation automatique. Le pilote apporte des preuves tangibles de tests passants, de couverture, de holdout et de mutations sur MBPP/16 et HumanEval/130, mais la validité sémantique n’est pas établie sur ces runs. Avant de revendiquer une acceptation de qualité, il faut obtenir des réponses Critique cohérentes sous le validateur strict et relancer les seules instances nécessaires ; SWE-bench reste conditionné à la réparation de l’environnement Docker sans nettoyage destructif.
