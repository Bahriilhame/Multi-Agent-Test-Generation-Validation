# HumanEval — audit Groq Desktop, 10 décembre 2026

## Périmètre et source de vérité

Audit en lecture seule des artefacts archivés, sans benchmark, appel API, workflow ou opération Docker. Source : `E:\\SmartTest-AI\\benchmark-pipeline\\20261210T033447Z_desktop_76b4c8a5`, `20261210T034157Z_desktop_df595c38` et `20261210T034518Z_desktop_fba7eae5` (manifestes, `benchmark_results.json`, `task_results.json`, exécutions Pytest, couverture, prompts/réponses, `llm_calls.json`, événements et rapports). Les valeurs ci-dessous viennent des artefacts présents, et priment sur les valeurs recopiées depuis l'interface.

Les trois exécutions déclarent HumanEval dataset fingerprint `b796127e…`, suite `partial`, graine 42, `openai/gpt-oss-120b`, 2 itérations, budget LLM 6, seuil 70, profils d'agents séparés. Les profils demandent 250 tokens à `critic_json_repair`, mais l'adaptateur Groq élève les sorties structurées GPT-OSS à 2048 tokens effectifs. Cette adaptation reste explicitement enregistrée et ne change pas le seuil de qualité. Les manifestes ne consignent pas les limites RPM/TPM configurées; la nouvelle régulation recommande de les configurer dans Settings avant les prochaines comparaisons.

## Résultats observés

| Instance | Référence (lignes/branches) | Direct | Multi-agent |
|---|---:|---|---|
| HumanEval/127 | 75 / 50 % | 5/5 générés passés, couverture 100/100 %, Critique commun évalué : technique 100, sémantique 87, global 96,75 | Erreur opérationnelle au Générateur après délai de 300 s; aucune suite exécutable ni Critique commun. Deux appels logiques (Analyste + Générateur), retries archivés 2, attente déclarée 20,5 s. Ce n'est pas un échec Pytest ni un rejet de pertinence. |
| HumanEval/124 | 87,5 / 75 % | 5/6 tests générés passent; Critique commun technique 49, sémantique/global indisponibles, verdict incertain. Le Critique commun direct a reçu HTTP 400 `json_validate_failed`, sans `failed_generation`. | 4/4 générés passent; 100/100 %; Critique interne technique 100 mais sémantique absente, donc interne incertain. Critique commun : technique 100, sémantique 78, global 94,5, accepté. Quatre appels logiques; cinq retries archivés, 47 s d'attente de retry. |
| HumanEval/130 | 88,89 / 83,33 % | 5/5 générés passent; 100/100 %; Critique commun 100 technique, 85 sémantique, 96,25 global. | Itération 0: deux tests passent, 100/100 %. Le Critique interne calcule 100 technique, 48 sémantique, composite 87 et rejette avec un diagnostic « tester n=2,3,4 »; aucun `repair_target` n'est routé. L'itération suivante appelle pourtant l'Analyste et le Générateur; l'Analyste répète la branche `n == 0` déjà couverte, puis le Générateur obtient HTTP 429. Le candidat exécuté de l'itération 0 reste valide : Critique commun 100 technique, 82 sémantique, 95,5 global, accepté. Opérationnellement le run est `ERROR`; qualité du meilleur candidat : accepté. Six appels logiques, sept retries, 95 s d'attente. |

Les résumés archivés indiquent pour /124 et /130 les sémantiques communes 78 et 82 (pas 69 et 81 repris dans certains affichages). Les valeurs canoniques sont dans `common-evaluator/evaluation.json`, `common-evaluation` du résultat et l'historique d'itération; l'interface a été corrigée pour distinguer score technique, sémantique, global, Critique interne et état opérationnel.

## Causes confirmées

1. **Quota partagé et reprises tardives.** Les appels des agents, du mode direct et du Critique commun faisaient leurs retries localement; aucun régulateur commun TPM/RPM ne réservait le budget estimé avant émission. Les artefacts /124 et /130 documentent 429 et reprises, et /127 combine 429, erreur réseau et timeout. La télémétrie historique ne garde pas toujours le nombre d'envois fournisseur exact ni les tokens d'une réponse refusée; on ne peut pas les reconstruire après coup. Les retries par appel et leur délai sont conservés.
2. **Analyste malgré les preuves déterministes.** /130 passe par un objectif de couverture initial (`n == 0`), ensuite mesure 100 % lignes/branches; une critique sans cible réparable (diagnostic mineur sans `repair_targets`) conduit néanmoins à une nouvelle analyse. Une recommandation libre n'est pas un objectif de génération vérifiable.
3. **Critique GPT-OSS fragile.** Sur /124 le prompt du Critique interne atteint 12 000 caractères et son JSON tronqué manque `summary`, feedback et stratégie. Le mode commun termine ensuite avec 78. Le profil demande 250 tokens pour réparation JSON; l'adaptateur impose 2048 effectifs avec le schéma strict, car le budget plus faible ne produisait pas de document valide. Sur /130 l'Analyste a fini avec `finish_reason=length` à 2048; le Générateur a répondu après retries, le Critique a produit une recommandation non routée.
4. **Compteurs et statut de candidat.** `task_results.json` conserve tests/exécutions de /124 et /130, mais certains champs `test_count` ou `suite_counts.generated_test_functions` sont absents/zéro. Dans /130, l'erreur d'une génération ultérieure masquait l'état du meilleur candidat exécuté. Les appels d'événements incluent des attentes de quota anciennes qui pouvaient être montrées comme état courant après la fin.
5. **Sémantique des holdouts.** Le holdout est le split public réservé à l'évaluateur dans ce protocole adapté; il n'est pas un oracle privé indépendant. Les résultats Holdout valident la séparation de la suite de tests exécutée, pas une mesure officielle HumanEval pass@k ni une absence de fuite durable entre expériences.

## Corrections appliquées

- `tools/llm_provider.py`, `tools/llm_usage.py`: contrôleur RPM/TPM partagé par endpoint+modèle, estimation prompt/sortie, réservations thread-safe, limites réglables par Settings/environnement, apprentissage des limites et fenêtres à partir des headers, Retry-After / reset requête ou tokens, attente plafonnée, annulation pendant l'attente et libération d'une réservation annulée avant envoi. Tentatives fournisseur et attentes de quota sont distinctes des retries réseau/429 et des réparations agentiques. Si Retry-After dépasse le budget d'attente local, l'adaptateur rend le 429 au lieu de reprendre trop tôt.
- `agents/generic_pipeline.py`, `graph/generic_workflow.py`: les gaps de branches issus d'AST/Coverage.py gardent la priorité; l'Analyste réutilise la couverture du meilleur candidat exécuté et filtre les branches déjà couvertes. Après un candidat complet, une rétroaction libre sans cible de réparation ne déclenche plus une nouvelle génération. Le prompt initial du Critique et son rattrapage JSON sont compacts; les dimensions, faits et seuils restent inchangés. Le validateur continue de relire jusqu'à trois findings des anciens artefacts, tandis que le nouveau schéma fournisseur en demande au plus deux.
- `experiments/benchmark_pipeline.py`: les enregistrements séparent état du workflow, verdict interne, verdict commun et candidat meilleur préservé; le nombre de fonctions de test est recalculé depuis le fichier généré. Les retries fournisseur sont inclus dans les tentatives historiques inférées, sans inventer l'usage tokens manquant.
- `desktop/backend/app/benchmarks.py`, `desktop/backend/app/main.py`, `desktop/src/components/BenchmarksView.tsx`, `desktop/src/App.tsx`, `desktop/backend/app/core.py`: compteurs tests hydratés depuis les artefacts, événements agent limités aux quatre agents principaux, événements techniques séparés, terminaux jamais affichés en `retry_wait`, métriques techniques/sémantiques/globales non confondues. Les candidats archivés HumanEval/MBPP peuvent être explicitement réévalués avec le Critique commun et les preuves Pytest enregistrées; aucun Docker ni nouveau workflow de génération n'est lancé. Chaque révision est stockée séparément sous `candidate-reviews/` avec provenance et événement dédié; l'historique original n'est pas écrasé.

## Protocole comparatif après corrections

Comparer les six instances gelées : MBPP/16, 453, 117 et HumanEval/127, 124, 130. Conserver la baseline archivée avant toute nouvelle série. Pour chaque instance, exécuter les trois stratégies dans le même run si possible (Reference, Direct, Multi-agent), même split visible/holdout, même version de dataset, même image Docker par projet, mêmes seuils, timeout et modèle. Configurer le même fournisseur/modèle et les mêmes limites documentées; exporter les manifestes et profils effectifs. Faire au moins trois répétitions avec ordre des stratégies permuté pour réduire l'effet d'état du quota. Ne pas agréger les instances en erreur comme zéros de qualité.

Rapporter séparément: tests générés réussis/échoués; fonctions générées/collectées; couverture ligne, branche et combinée baseline/dernier/meilleur; mutants tués et dénominateurs globaux/incrémentaux; Critique commun technique, sémantique, global et verdict; Holdout public; états opérationnels et erreurs fournisseur; réparations ciblées réellement routées; appels logiques, tentatives fournisseur, retries, attente quota, tokens réels/estimés, temps LLM actif, Docker, mutation et durée totale. Comparer les stratégies sur les mêmes instances valides pour chaque métrique et conserver à part les runs incomplets. Les résultats adaptés ne sont pas les scores officiels HumanEval/MBPP.

## Vérifications à faire par l'utilisateur

Aucune expérimentation réelle n'a été relancée pendant cette correction. Configurer RPM/TPM depuis Desktop Settings à partir des limites visibles dans le compte Groq, puis lancer d'abord les trois instances HumanEval en gardant les mêmes profils. Vérifier particulièrement l'annulation en attente de quota, le décompte des tentatives, /130 arrêtant après l'absence de cible, la récupération du candidat /130 malgré un échec ultérieur, et la réévaluation manuelle d'une archive sans Docker. Répéter ensuite sur MBPP/16, 453, 117 avec la même configuration.
## Compléments d'analyse des tests, mutations et temps

L'échec direct sur HumanEval/124 mérite une attribution plus fine qu'« assertion erronée ». La docstring source décrit explicitement `04-30-2022` comme une date valide au format `mm-dd-yyyy`. Le test généré vérifie précisément cette attente, mais l'implémentation renvoie `False`: la condition `if month == 2 and day < 1 or day > 29` applique en pratique `day > 29` à tous les mois. C'est une preuve de défaut de source par contradiction avec le contrat documenté. Pytest a donc observé un test qui révèle une anomalie de la solution de référence. Dans le protocole courant, cette suite reste `failed` et le Critique direct reste incertain; on ne requalifie pas le candidat en accepté sans règle commune explicite de détection de défauts HumanEval. Le multi-agent, lui, n'a pas généré le cas jour 30 d'avril.

| Instance / stratégie | Appels logiques | Tentatives fournisseur connues/inférées | Retries | Attente retry | Durée cumulée des appels LLM | Usage tokens prompt/sortie archivé | Mutation |
|---|---:|---:|---:|---:|---:|---:|---|
| /127 direct | 2 | 2 | 0 | 0 s | 6,59 s | 3 941 / 2 185 | globale 3/3; incrémentale 1/1 (100 %) |
| /127 multi | 2 | 3 (inférées du call échoué + 2 retries) | 2 | 20,5 s | 305,27 s | 2 825 / 1 989; un appel sans tokens persistés | non exécutée, aucun candidat Pytest |
| /124 direct | 2 | au moins 2; tokens du Critique absents | 0 enregistrés | 0 s | 9,40 s | 857 / 1 006; Critique sans usage persisté | sautée après test échoué |
| /124 multi | 4 | au moins 9; un échec sans tokens | 5 | 47 s | 66,48 s | 9 216 / 4 305; un appel sans usage persisté | globale 3/3; incrémentale 2/2 (100 %) |
| /130 direct | 2 | 2 | 0 | 0 s | 8,64 s | 4 238 / 3 161 | globale 3/3; incrémentale 0 mutant, score incrémental n/a |
| /130 multi | 6 | au moins 13; un échec sans tokens | 7 | 95 s | 119,09 s | 15 930 / 7 190; un appel sans usage persisté | globale 3/3, mais les 3 mutants étaient déjà tués par la référence; incrémentale 0, score n/a |

Les tentatives historiques sans champ explicite sont inférées par `1 + provider_retries` lorsqu'un appel a abouti/échoué; ce n'est pas une mesure serveur vérifiée. Les temps d'appel archivés incluent les attentes lorsque l'appel était bloqué. `llm_active_seconds` corrigera cette mesure pour les nouvelles exécutions; les historiques incomplets ne peuvent pas fournir cette séparation exacte. Les dénominateurs de mutation sont très petits (3 mutants générés) et ne doivent pas être généralisés.

HumanEval/130 confirme l'écart entre couverture agrégée et valeur propre des tests générés: le test officiel visible appelle `tri(5)`, tandis que les deux tests générés ciblent `tri(0)` et `tri(1)`. Ils ajoutent le chemin `n == 0` mais les mutations enregistrées sont toutes déjà détectées par la référence; l'incrément de mutation est donc nul. La suggestion du Critique d'ajouter n=2/3/4 est une piste de diversité comportementale, pas un défaut prouvé. Elle reste visible dans le rapport du Critique, mais sans cible vérifiée elle ne déclenche pas de réparation. Elle ne doit pas être présentée comme une assertion erronée.

## Vérifications locales après modifications

- `python -m pytest tests/test_llm_provider.py tests/test_generic_workflow.py tests/test_benchmark_pipeline.py desktop/backend/tests -q` : **232 passed, 1 skipped**. Deux avertissements préexistants de collecte TypedDict et dépréciation Starlette.
- `npm test -- --run` dans `desktop` : **24 passed**.
- `npm run build` dans `desktop` : **réussi** (`tsc -b` + Vite production).
- `python -m py_compile` sur le fournisseur, la télémétrie, les agents, LangGraph, le lanceur benchmark et l'API Desktop : **réussi**.
- `git diff --check` : **réussi** (avertissements Git de conversion CRLF seulement).

Aucun appel Groq/Ollama, aucun workflow complet, aucun benchmark, aucune préparation ni opération Docker n'a été lancé. Les corrections n'écrivent pas dans les trois runs archivés sur E:.

