# Rapport de validation SmartTest-AI — 25 novembre 2026

## Résumé

Cette passe a corrigé des défauts du routage critique/générateur et du runner Docker, puis a validé les tests locaux et le runner avec Docker. Le run Ollama réel a montré un vrai cycle de génération, de critique et de deux réparations; il n'a pas atteint un état final accepté. Le modèle a persisté à recommander deux assertions identiques à celles qu'il disait incorrectes. Un filtre de contradiction et un test de régression ont été ajoutés après l'observation.

## Résultats vérifiés

- `python -m pytest -q` : **109 tests passés** après les derniers correctifs.
- `python -m compileall -q agents/generic_pipeline.py tools/critic_schema.py sandbox/generic_runner.py experiments/generic_mutation.py platform_cli.py tests/test_generic_workflow.py` : terminé sans erreur.
- `git diff --check` : terminé sans erreur; seuls des avertissements de conversion LF/CRLF sont affichés par Git.
- Runner Docker isolé, test court réel avant l'arrêt du daemon : 3 tests passés; rapports JUnit, `.coverage`, JSON coverage et journal exportés. Ce cas ne couvrait que l'addition : 44,44 % des lignes, 0 % des branches. Docker est désormais indisponible dans cette session (`Docker Desktop is unable to start`).
- Le premier essai de mutation, qui affichait 3/3 (100 %), est **invalide** : sa copie omettait `tests/conftest.py`, donc tous les cas échouaient sur la fixture `calculator` avant d'exécuter les mutations. Ce score ne mesure pas la capacité des tests à détecter des défauts. Le rapport initial est conservé comme trace de l'erreur; le nouveau parcours a des tests de régression pour conserver les fixtures et exclure les erreurs de collecte, mais son essai Docker réel attend le redémarrage du daemon.

## Run réel Ollama et Docker

Commande lancée :

```powershell
python platform_cli.py run .\experiments\controlled_projects\math_service --iterations 2 --repair-attempts 2 --llm-timeout 600 --timeout 180
```

Run : `experiments/projects/math_service/20261125T032254Z_7c6d7964/`.

- Le projet et ses dépendances ont été détectés; le baseline a trouvé 2 tests existants, sans échec.
- L'analyste n'a pas produit de JSON valide aux deux appels. Le fallback AST a créé un plan pour trois fonctions.
- Le générateur a créé cinq tests; Docker a passé 7/7 tests (5 générés + 2 existants) à chaque exécution observée.
- Le journal pytest mesure 100 % de lignes et 100 % de branches pour la suite complète générée. Le processus CLI avait chargé une version antérieure du runner avant le correctif d'export; ses objets d'exécution ont donc écrit `coverage_after: null`, malgré le journal pytest. Un test Docker court lancé après rechargement du code confirme que l'export corrigé donne bien le JSON de couverture.
- Le critique sémantique a d'abord donné 18/100, puis 76,5/100. Il a identifié à juste titre l'absence de vérification du message `ValueError`; cette alerte a été réparée et vérifiée au passage suivant.
- Il a aussi signalé comme erronées les deux assertions correctes `-10 / -2 == 5` et `10 / 2 == 5`, en suggérant exactement les mêmes assertions. Le ledger a gardé ces problèmes en `IN_PROGRESS`, sans les fermer parce que pytest passait. Les réparations répétées n'ont pas résolu ces faux positifs.
- Le run a été interrompu au début du cycle de l'itération suivante, sans rapport terminal ni statut final. Il ne doit donc pas être présenté comme un succès complet. L'historique et les réponses intermédiaires sont conservés dans le dossier du run.

## Corrections apportées dans cette continuation

- Le schéma critique écarte maintenant une recommandation qui répète textuellement l'assertion qu'elle prétend corriger, ainsi qu'une suggestion de changement d'attendu non étayée par le contrat.
- Le générateur ajoute `import pytest` lorsqu'il reconnaît `pytest.raises` et peut mettre à jour le fichier de candidat courant, tout en conservant les fichiers par tentative.
- Le runner garde ses rapports dans un tmpfs de 256 MiB, exécute les tests sous `tester`, limite le journal, lit seulement quatre fichiers nommés et bornés, puis nettoie le conteneur. Les tests de régression couvrent l'export, la limite de taille et le timeout.
- Une option `--mutation-testing --max-mutants N` lance des mutations AST sur des copies du projet, vérifie d'abord le baseline, produit JSON/Markdown et inclut les mutants survivants dans le contexte envoyé au critique.
- Les copies de mutation conservent maintenant les tests et fixtures du projet, et vivent hors du dossier d'expérience pour ne pas être retirées par le staging Docker. Une mutation n'est comptée que si des tests sont collectés et qu'aucune erreur de fixture/collecte n'est signalée.

## Audit de sécurité Docker

Pour le conteneur de test : réseau désactivé, montage source en lecture seule, système racine en lecture seule, `no-new-privileges`, limites mémoire/CPU/processus, `tmpfs` borné, exécution des tests par `tester` et nettoyage explicite. Un superviseur minimal UID 0 conserve le tmpfs pour l'export; ses capacités sont réduites à `SETUID` et `SETGID`, nécessaires pour changer vers `tester`.

Limites restantes : le build de l'image de dépendances utilise le réseau et n'a pas encore de limites CPU/mémoire explicites; il exécute les hooks de paquets dans l'image. Docker Desktop a ensuite indiqué `Docker Desktop is unable to start`, ce qui a empêché les vérifications benchmark suivantes. Docker, son daemon et le noyau hôte restent dans la frontière de confiance.

## Benchmarks et comparaison

- Les commandes d'aide HumanEval, MBPP et SWE-bench ont fonctionné. Le code distingue HumanEval/MBPP (génération de tests de fonctions) de SWE-bench (évaluation officielle de résolution de patchs).
- Une tentative baseline-only HumanEval et MBPP a créé ses métadonnées mais n'a pas fini la construction de l'image; elle a été arrêtée. Aucun résultat de tâche n'est revendiqué.
- Aucun run SWE-bench n'a été lancé.
- La comparaison contrôlée **baseline / Single-Agent / Multi-Agent** n'est pas implémentée. Les expériences checkout existantes et les adapters HumanEval/MBPP n'emploient pas des budgets identiques; leurs scores ne sont pas une comparaison équitable.
- La mutation générique est implémentée et couverte par les tests locaux. Aucun score de mutation réel fiable n'est encore disponible; elle n'a pas été activée dans un run complet du workflow LLM.

## Travail restant

1. Relancer le run complet `math_service` après redémarrage de Docker, avec le runner chargé depuis le début et le filtre critique ajouté.
2. Corriger les prompts/contrats du critique pour qu'il justifie les attendus par le code ou la documentation plutôt que de répéter une assertion.
3. Isoler et limiter les builds de dépendances.
4. Intégrer une expérience contrôlée baseline/Single-Agent/Multi-Agent avec mêmes snapshots, budgets et critères.
5. Exécuter de bout en bout les adapters HumanEval/MBPP et une tâche SWE-bench dans leurs environnements prévus.
