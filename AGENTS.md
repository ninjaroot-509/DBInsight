
## DBInsight — règles de contribution

- Compte GitHub autorisé : ninjaroot-509. Vérifier l'identité authentifiée, le propriétaire/remote, la branche et l'état Git avant chaque écriture. Respecter l'auteur Git légitime ; ne jamais falsifier l'auteur ou créer une autre identité.
- Ne pas ajouter d'attribution promotionnelle IA non demandée dans le code, README, commits, issues ou PR ; pas de trailer Co-authored-by inventé. Préserver toutes les attributions/licences requises, contributions existantes, et toute information imposée par GitHub, Codex ou une politique applicable. Ne jamais modifier les métadonnées pour masquer ou falsifier la provenance.
- Issues uniquement pour bugs, fonctionnalités, tests et améliorations réels. Rechercher les tickets/PR déjà ouverts avant de créer ; prioriser et lier chaque PR à l'issue pertinente. Aucun ticket artificiel ni répétitif.
- Branches dédiées ; commits atomiques et Conventional Commits (feat, fix, refactor, test, docs, perf, chore). Séparer implementation, tests et documentation uniquement lorsqu'il existe une distinction logique. Aucun commit vide, historique réécrit ou fractionnement artificiel.
- PRs ciblées, résumé honnête, résultats de tests réels, risques et limites. Pousser uniquement la branche autorisée ; ne pas forcer push ni fusionner sans autorisation et checks requis. Si une PR pertinente reste ouverte, l'améliorer plutôt que créer un doublon.
- Ne pas traiter le nombre de contributions comme un objectif. Préférence pour plusieurs livrables utiles et indépendants uniquement s'ils sont justifiés. Qualité, tests, CI, documentation, sécurité et maintenabilité avant volume.
- Pas de secrets, tokens, .env réels ni données clients dans Git, issues, logs ou PR. Exemples synthétiques seulement. Pas d'exécution sur un système de production sans autorisation explicite.
- En fin de session : liens vers issues/PRs, commits, tests exécutés (succès/échec/non exécutés), état CI et prochaine action. Si aucun changement utile n'est justifié, le dire et terminer sans commit ni PR.

## Plan

Stack : Python, PostgreSQL, FastAPI, React, pytest.
Objectif : analyse de performances PostgreSQL : requêtes lentes, plans EXPLAIN, statistiques d'index, suggestions, locks, connexions, transactions longues, tailles tables/index et comparaisons.
MVP : analyseur read-only sur PostgreSQL local synthétique, rapport et tests. Jamais EXPLAIN ANALYZE ni SQL d'optimisation sur production sans autorisation. Distinguer mesures et recommandations ; masquer secrets et données sensibles des requêtes.

Critère de validation du MVP — Comparer un rapport aux statistiques locales et vérifier la suppression des valeurs sensibles.

## Vérification

uv run --isolated --no-project --python 3.12 python -m unittest test_setup.py

Ce contrôle vérifie uniquement les prérequis et la documentation. Lors du premier développement, verrouiller les dépendances et ajouter le test fonctionnel décrit ci-dessus.
