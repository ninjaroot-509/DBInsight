# DBInsight

Projet en préparation sous licence MIT. Le MVP reste à implémenter.

## Plan de travail

Stack : Python, PostgreSQL, FastAPI, React, pytest.
Objectif : analyse de performances PostgreSQL : requêtes lentes, plans EXPLAIN, statistiques d'index, suggestions, locks, connexions, transactions longues, tailles tables/index et comparaisons.
MVP : analyseur read-only sur PostgreSQL local synthétique, rapport et tests. Jamais EXPLAIN ANALYZE ni SQL d'optimisation sur production sans autorisation. Distinguer mesures et recommandations ; masquer secrets et données sensibles des requêtes.

Critère de validation du MVP — Comparer un rapport aux statistiques locales et vérifier la suppression des valeurs sensibles.

## Vérification

uv run --isolated --no-project --python 3.12 python -m unittest test_setup.py

Ce contrôle vérifie uniquement les prérequis et la documentation. Lors du premier développement, verrouiller les dépendances et ajouter le test fonctionnel décrit ci-dessus.
