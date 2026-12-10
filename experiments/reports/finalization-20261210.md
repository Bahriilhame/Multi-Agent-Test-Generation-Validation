# Finalisation SmartTest-AI — état au 10 décembre 2026

## Périmètre

Ce bilan consolide les audits MBPP et HumanEval, les six instances pilotes les plus récentes, les corrections de métriques et de télémétrie, ainsi que la stabilisation de la suspension fournisseur. Les sources des benchmarks, les rapports historiques et les projets analysés n'ont pas été réécrits. Aucun benchmark, workflow Desktop, appel Groq/Ollama, téléchargement ou opération Docker n'a été lancé pendant cette finalisation. Les commandes de validation ci-dessous n'utilisent que des tests locaux et mocks.

Le nouveau rapport académique complet est livré séparément dans `E:\SmartTest-AI-Academic-Report\Report_2026-12-10\` : DOCX éditable, PDF, source Markdown, données et scripts de construction. Il comporte 10 chapitres, environ 15 900 mots et 42 pages rendues. Les captures de l'interface y sont des emplacements explicitement signalés, pas des captures prétendument réelles. Les champs auteur, établissement et encadrement restent à compléter.

## Causes confirmées et corrections

### Résultats expérimentaux et comparabilité

- Les audits archivés montrent que `Coverage.py percent_covered` est une mesure combinée. Elle ne peut pas être présentée comme la couverture des lignes. Le moteur versionne maintenant les résultats en `coverage_metric_version: 2.0`, conserve séparément statements/lignes, branches et ratio combiné. Les historiques sans preuve détaillée sont étiquetés comme métrique combinée ancienne plutôt que recalculés par supposition.
- Les agrégations benchmark conservent les états d'erreur et les valeurs absentes. Les comparaisons ne doivent agréger que les mêmes instances valides pour la métrique en question. Le rapport de données pilote expose les états et métriques internes/communes en colonnes séparées.
- Les audits historiques MBPP et HumanEval expliquent les écarts entre test exécuté, score technique, score sémantique, score global et verdict. Un score technique de 100 ne constitue pas une validation sémantique. Les résultats `UNCERTAIN` demeurent incertains; aucun seuil ni verdict n'a été forcé.
- Les mutations globales, supplémentaires et incrémentales sont rapportées avec leurs dénominateurs distincts quand les preuves le permettent. Les anciennes valeurs ne sont pas réécrites.

### Télémétrie et état du fournisseur

- Un HTTP 429 TPD ne peut pas être résolu par les retries courts prévus pour TPM/RPM. Le classifieur du fournisseur l'identifie comme quota quotidien épuisé, conserve `Retry-After`, classe l'erreur et évite les retries de la même requête qui ne peuvent réussir dans ce délai.
- Le lanceur benchmark persiste un état `provider_suspended`, arrête les stratégies suivantes, conserve les résultats déjà terminés et reprend le même run après disponibilité. Les tâches terminées ne sont pas relancées.
- Une lacune subsistait dans le graphe courant : le Critique absorbait l'exception générale comme indisponibilité sémantique. Le signal TPD est désormais transporté dans l'état LangGraph, stoppe le routage de réparation, apparaît dans le rapport comme suspension opérationnelle et préserve séparément le verdict du candidat. Le benchmark saute aussi son Critique commun postérieur lorsque le graphe est suspendu; il garde le candidat et laisse le verdict commun en attente. La reprise ne transforme pas un candidat incertain en candidat accepté.
- La durée d'attente fournisseur, les retries réseau/quota, les appels logiques et les réparations sont conservés comme mesures différentes. Cette finalisation n'a pas vérifié les nouveaux compteurs contre un fournisseur réel.

### Artefacts et interface Desktop

- La vue Benchmarks réutilise les configurations sauvegardées et les événements/artefacts existants. Le statut de quota quotidien offre une reprise explicite; la relance de l'évaluateur commun est indiquée comme une réévaluation des preuves enregistrées sans génération ni exécution Docker.
- La couverture historique et actuelle est présentée distinctement. Les métriques indisponibles restent vides; les artefacts sources sont préservés.
- Les corrections UI et les tests de ce cycle gardent Projects et Benchmarks isolés. Cette vérification est automatisée; aucune capture d'écran des nouvelles interactions n'a été produite pendant le cycle.

## Résultats pilotes archivés

Les sources détaillées sont `experiments/reports/mbpp-groq-desktop-audit-20261210.md`, `experiments/reports/humaneval-groq-desktop-audit-20261210.md` et `E:\SmartTest-AI-Academic-Report\Report_2026-12-10\data\pilot_results.csv`.

| Corpus / instance | Référence observée | Direct | Multi-agent | Interprétation prudente |
|---|---|---|---|---|
| MBPP/16 | PASS | PASSED | ACCEPTED; sémantique interne 72 | Les trois stratégies exécutent; les suites et scores de pertinence diffèrent. |
| MBPP/453 | PASS | erreur syntaxique | UNCERTAIN; sémantique interne 69 | Le résultat direct est une erreur de génération, pas un échec comportemental. L'incertitude multi-agent n'est pas une acceptation. |
| MBPP/117 | PASS | 5/6, FAILED | ACCEPTED; 4/4, deux itérations, sémantique interne 81 | Valeur ajoutée observée sur cette instance; pas une preuve générale sur MBPP. |
| HumanEval/127 | PASS | PASSED; commun 100 technique / 27 sémantique / 81,75 global | UNCERTAIN; interne 100 technique / 25 sémantique / 81,25 composite | La couverture parfaite ne remplace pas la pertinence. Le holdout déclaré reste un protocole adapté, pas un score officiel HumanEval. |
| HumanEval/124 | PASS | PASSED; commun technique 100, sémantique 25, incertain | UNCERTAIN; interne technique 100 / sémantique 27 / composite 81,75 | Des résultats techniques élevés ne suffisent pas à franchir le contrôle sémantique. |
| HumanEval/130 | PASS | PASSED; commun technique 100, sémantique 30, incertain | UNCERTAIN; interne technique 100 / sémantique 35 / composite 83,75 | Le statut opérationnel et la qualité du candidat sont des dimensions distinctes. |

Les trois pilotes HumanEval cités ici sont les runs `20261210T045523Z_desktop_a9340411`, `20261210T045134Z_desktop_dfe56bc3` et `20261210T044504Z_desktop_b18afd29`. Les runs 03:xx archivés sont un lot distinct décrit dans l'audit dédié. Les données ne justifient ni une généralisation statistique, ni un classement ferme des stratégies sur six instances.

## Fichiers de code concernés dans le cycle de stabilisation

- `tools/llm_provider.py`, `tools/llm_usage.py` : classification de quota, Retry-After, régulation et télémétrie.
- `graph/generic_workflow.py`, `graph/state.py`, `agents/generic_pipeline.py` : propagation/suspension TPD, arrêt des réparations après quota quotidien et statut opérationnel explicite.
- `experiments/benchmark_pipeline.py`, `experiments/generic_mutation.py` : suspension/reprise de benchmark, conservation des résultats et métriques de mutation.
- `desktop/backend/app/benchmarks.py`, `desktop/backend/app/core.py`, `desktop/backend/app/main.py` : états et artefacts Desktop, persistance des métriques.
- `desktop/src/App.tsx`, `desktop/src/components/AIWorkflowView.tsx`, `desktop/src/components/BenchmarksView.tsx`, `desktop/src/liquid.css` : affichage des métriques et états benchmark.
- Tests de régression : `tests/test_generic_workflow.py`, `tests/test_benchmark_pipeline.py`, `tests/test_llm_provider.py`, `desktop/backend/tests/`, `desktop/src/App.test.tsx`.

Le dépôt était déjà modifié au début du cycle. Aucun fichier utilisateur ou résultat antérieur n'a été remis à zéro. `desktop/tsconfig.tsbuildinfo`, `llm_calls.json` et les autres fichiers déjà modifiés restent préservés.

## Vérifications réalisées

| Vérification | Résultat |
|---|---|
| Tests Python du dépôt | `223 passed`, 1 avertissement pytest de collecte sur `TestingState` (TypedDict) |
| Tests backend Desktop | `69 passed` |
| Tests frontend Vitest | `24 passed` |
| Build frontend production | Réussi (`tsc -b` et Vite, 1 592 modules transformés) |
| `git diff --check` | Réussi; Git signale uniquement les conversions de fins de ligne LF→CRLF configurées |
| Régression quota TPD du Critique | Passe; vérifie suspension et routage direct vers finalisation |
| Régression quota TPD du benchmark | Passe; vérifie qu'aucun Critique commun n'est appelé après la suspension et que le candidat est conservé |
| Workflow réel / API / benchmark / Docker | Non exécutés, conformément au périmètre |

Une invocation backend depuis le sous-répertoire `desktop/backend` a échoué à la collecte, car le répertoire racine du dépôt n'était pas dans le chemin d'import. La commande correcte depuis la racine est celle utilisée pour obtenir les 69 tests réussis ci-dessus.

## Commandes de validation reproductibles

Depuis la racine du dépôt :

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest desktop\backend\tests -q
cd desktop
npm test -- --run
npm run build
cd ..
git diff --check
```

Reprise réelle à effectuer par l'utilisateur après retour du quota : dans **Benchmarks → Historique**, sélectionner l'expérience `provider_suspended`, vérifier le délai fournisseur et la configuration archivée, puis choisir **Reprendre**. Avant cela, contrôler dans Settings les profils par agent et limites RPM/TPM. Cette reprise peut entraîner des appels API facturables; elle n'a pas été lancée ici. Pour consulter les preuves sans régénérer, ouvrir les artefacts du run ou utiliser l'action d'évaluation commune explicitement nommée.

## Limites restantes

1. Les six instances MBPP/HumanEval sont un petit pilote. Elles ne mesurent pas la généralisation à des projets logiciels variés et ne remplacent pas les scores officiels des benchmarks.
2. Les protocoles holdout sont des évaluations adaptées au projet. Leur indépendance dépend de la séparation effective des tests visibles et réservés; les petites tailles de holdout limitent la portée des taux.
3. Les valeurs historiques ne peuvent être corrigées que si les rapports/JSON de couverture, événements, appels et exécutions nécessaires sont présents. Les sources canoniques gardent leurs anciennes valeurs lorsque ces preuves manquent.
4. SWE-bench reste dépendant d'un stockage Docker sain et des images/dépendances compatibles. Aucun diagnostic de reprise ni exécution n'a été refait dans ce cycle.
5. La suspension TPD et sa reprise ont une couverture de tests locale, mais la reprise après une vraie réinitialisation quotidienne n'a pas été vérifiée contre Groq.
6. Le build vérifié est le build frontend de production (`npm run build`), pas un empaquetage Electron signé ou une installation Desktop complète.
7. Le rapport académique doit recevoir les données institutionnelles et captures Desktop réelles avant soutenance; ses emplacements visuels ne sont pas des preuves d'exécution.
