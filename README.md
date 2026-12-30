# DBInsight

Projet sous licence MIT en cours de développement. Une première version du MVP fournit un rapport PostgreSQL local en lecture seule et des outils de résumé et de comparaison hors ligne. Le reste du plan de travail demeure à réaliser.

## Plan de travail

Stack : Python, PostgreSQL, FastAPI, React, pytest.
Objectif : analyse de performances PostgreSQL : requêtes lentes, plans EXPLAIN, statistiques d'index, suggestions, locks, connexions, transactions longues, tailles tables/index et comparaisons.
MVP : analyseur read-only sur PostgreSQL local synthétique, rapport et tests. Jamais EXPLAIN ANALYZE ni SQL d'optimisation sur production sans autorisation. Distinguer mesures et recommandations ; masquer secrets et données sensibles des requêtes.

Critère de validation du MVP — Comparer un rapport aux statistiques locales et vérifier la suppression des valeurs sensibles.

## Vérification

uv run --isolated --no-project --python 3.12 python -m unittest test_setup.py

Ce contrôle vérifie uniquement les prérequis et la documentation. Lors du premier développement, verrouiller les dépendances et ajouter le test fonctionnel décrit ci-dessus.

## Rapport local

Le premier rapport contient uniquement des agrégats sur les tables utilisateur : nombre de tables, taille totale (tables et index) et compteurs de scans. Il ne lit ni le contenu des tables ni le texte des requêtes. Les compteurs PostgreSQL sont cumulatifs et peuvent être mis à jour avec un délai ; ils ne constituent pas des recommandations. La taille inclut les objets associés et peut évoluer pendant la collecte.

Le champ `client_connections` compte les connexions client à la base courante au moment de la collecte, y compris celle de DBInsight ; il exclut les processus internes et ne révèle aucune information individuelle sur les sessions.

Les champs `granted_database_locks` et `waiting_database_locks` comptent les verrous rattachés à la base courante, accordés ou en attente. Ces mesures ponctuelles incluent les verrous du rapport lui-même et excluent ceux qui ne sont pas associés à une base, notamment les verrous de transaction. Elles ne contiennent aucun détail sur les sessions ou les objets verrouillés.

Les champs `user_indexes` et `total_index_bytes` indiquent le nombre et la taille totale des index des tables utilisateur. Cette taille est déjà incluse dans `total_relation_bytes` : il ne faut pas additionner les deux. Les tailles peuvent évoluer pendant la collecte.

`visible_open_transactions` compte les transactions ouvertes des connexions clientes de la base courante, à l'exclusion du rapport. `oldest_visible_transaction_seconds` donne l'âge en secondes de la plus ancienne, ou `null` si aucune n'est visible. La visibilité de `xact_start` dépend des droits PostgreSQL : sans les privilèges nécessaires, ces mesures peuvent omettre les sessions d'autres utilisateurs. Elles ne contiennent ni requête ni identité de session et ne constituent pas une recommandation.

`slow_query_groups_mean_1s` compte les groupes de requêtes de la base courante dont le temps moyen d'exécution atteint une seconde, selon `pg_stat_statements`. C'est un cumul depuis la dernière réinitialisation des statistiques, pas un nombre d'exécutions lentes individuelles. Le champ vaut `null` si l'extension n'est pas installée ou préchargée. Le rapport ne demande pas le texte des requêtes et ne renvoie que le nombre agrégé.

Avec Python 3.12, uv et un serveur PostgreSQL **local de test**, installer les dépendances verrouillées puis lancer :

```sh
uv sync --locked
uv run --locked dbinsight --socket-dir /chemin/absolu/vers/socket --port 5432 --database postgres --user utilisateur
```

La connexion utilise uniquement un socket Unix local et une transaction en lecture seule. Utiliser un compte disposant des droits de lecture nécessaires ; ne pas utiliser de données sensibles pour les essais.

## Résumé de plan JSON local

`uv run --locked dbinsight-plan /chemin/plan.json` lit un fichier JSON EXPLAIN déjà disponible, sans connexion ni exécution SQL. Il renvoie uniquement le nombre de nœuds, la profondeur et les estimations de coût total et de lignes du nœud racine. Les noms d'objets, expressions, littéraux et autres champs ne sont pas renvoyés. Ces estimations ne sont pas des mesures réelles ni des recommandations ; la taille du fichier est limitée à 5 Mo. Utiliser uniquement des données synthétiques pour les essais.

L'estimation du nombre de lignes doit être un entier non négatif ; le coût peut être fractionnaire.

Le résumé inclut `disk_sort_nodes` et `disk_sort_space_kb` pour les nœuds `Sort` dont le type d'espace est `Disk`. Le second additionne les valeurs `Sort Space Used` des nœuds en kilo-octets (KiB, unités PostgreSQL). Les détails des workers ne sont pas additionnés : les valeurs décrivent seulement les champs au niveau des nœuds et peuvent omettre l'activité des workers. Si un nœud `Sort` n'a pas de type connu, les deux résultats valent `null` ; si un tri disque n'a pas de taille, seul le total de taille vaut `null`. Un plan sans nœud `Sort` donne zéro. Ces données ne sont disponibles que si le plan fourni les contient ; aucun SQL n'est exécuté.

## Comparaison locale de rapports

`uv run --locked dbinsight-compare avant.json apres.json` compare hors ligne les champs numériques connus de deux rapports agrégés, sans recopier les autres champs. `missing` indique une valeur absente ; `reset_or_changed` indique une baisse d'un compteur de scans ou un changement de l'horodatage PostgreSQL `stats_reset` ; dans ces cas la variation est `null`. Pour les autres compteurs, `continuity_unverified` accompagne la différence calculée : même si les horodatages sont identiques, les remises à zéro individuelles, une collecte concurrente ou des bases différentes peuvent fausser la comparaison. Les anciens rapports sans horodatage restent lisibles et leur continuité est inconnue. Vérifier que les rapports concernent la même base et une période comparable. Les mesures non concernées par ces limites utilisent le statut `ok`. Les statistiques de requêtes lentes sont comparées comme un nombre de groupes, non comme un compteur d'exécutions. Les fichiers sont limités à 5 Mo chacun.

Les comptes et tailles en octets doivent être des entiers non négatifs ; l'âge des transactions peut être un nombre fractionnaire de secondes. Les valeurs booléennes et non finies sont refusées.

Pour exécuter aussi le test fonctionnel, PostgreSQL (y compris `pg_config`, `initdb` et `pg_ctl`) doit être installé :

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --locked python -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 uv run --locked python -m unittest test_setup.py
```

`visible_long_transactions_60s` compte les transactions clientes visibles âgées d’au moins 60 secondes dans la base courante, hors session du rapport. Les mêmes limites de visibilité s’appliquent ; ce seuil est une mesure, pas une recommandation.

`visible_long_active_transactions_60s` et `visible_long_idle_transactions_60s` distinguent les états PostgreSQL `active` et `idle in transaction` parmi ces transactions. Les autres états, notamment `idle in transaction (aborted)`, ne sont inclus dans aucun des deux sous-comptes. Les limites de visibilité sont identiques.

`visible_aborted_state_sessions_60s` compte les autres sessions clientes visibles de la base courante dans l’état `idle in transaction (aborted)` depuis au moins 60 secondes, selon `state_change`. Il s’agit de la durée dans cet état, et non de l’âge de la transaction ; les sessions sans horodatage visible sont exclues. La comparaison indique `visibility_unverified`, ou `missing` pour un ancien rapport sans ce champ.

`blocked_client_sessions` compte les connexions clientes de la base courante dont le type d’attente PostgreSQL est `Lock`, hors session du rapport. Il compte des sessions, y compris celles en attente de verrous non associés directement à une base ; il ne révèle ni identifiants ni requêtes. La visibilité dépend des droits PostgreSQL.

Le résumé EXPLAIN contient `scan_counts` : comptes des nœuds Seq Scan, Index Scan, Index Only Scan, Bitmap Heap Scan et Bitmap Index Scan. `other` regroupe tous les autres nœuds, y compris les types absents ou inconnus ; leurs noms ne sont jamais retournés.

`dbinsight-compare-plans avant.json apres.json` compare hors ligne deux résumés produits par `dbinsight-plan` : différences des estimations de coût et de lignes et des comptes de scans connus. Les champs absents sont signalés `missing`, notamment pour les résumés anciens sans `scan_counts` ; les champs inconnus ne sont pas copiés. Les estimations ne sont pas des mesures réelles ni des recommandations. Fichiers limités à 5 Mo chacun.

La comparaison inclut aussi les différences signées du nombre de nœuds (`plan_nodes`) et de la profondeur maximale (`max_depth`), calculées après moins avant. Un champ absent est signalé `missing`.

Elle compare également `disk_sort_nodes` et `disk_sort_space_kb` par différence signée après moins avant. Une valeur `null` ou absente dans l'un des résumés donne `missing`, sans variation ; zéro reste une valeur connue. Ces mesures au niveau des nœuds peuvent omettre les workers et ne sont comparables que pour des plans et collectes appropriés ; elles ne sont pas des recommandations.

`user_index_scans`, `user_index_entries_read` et `user_index_rows_fetched` sont les sommes des compteurs `idx_scan`, `idx_tup_read` et `idx_tup_fetch` de `pg_stat_user_indexes`. Ce sont des statistiques cumulées, éventuellement retardées et réinitialisables ; les compteurs par index peuvent être remis à zéro individuellement. Les différences sont donc marquées `continuity_unverified`, même si `stats_reset` ne change pas. Ces mesures ne sont pas des recommandations et ne doivent pas être additionnées au compteur de scans de tables.

`active_client_sessions`, `inactive_client_sessions` et `unknown_client_sessions` comptent les autres connexions clientes de la base courante selon leur état PostgreSQL : `active`, tout autre état connu (dont `idle in transaction`) et état non visible ou nul. Ces comptes excluent la session du rapport, contrairement à `client_connections`. Quand PostgreSQL masque aussi le type de processus, `unclassified_database_sessions` compte séparément les sessions de la base dont le type est inconnu : elles ne sont pas nécessairement clientes et ne figurent pas dans les trois comptes clients. La visibilité dépend des droits PostgreSQL ; les états sont ponctuels et aucune identité ni requête n’est retournée.

Les comparaisons des connexions, états de sessions et transactions visibles utilisent `visibility_unverified` avec une variation `null` : des rôles ou permissions différents peuvent modifier les comptes observés sans changement réel du nombre de sessions. Ce statut reste prudent même si les comptes de sessions non classifiables sont identiques. Un champ absent dans un ancien rapport reste `missing`.

`estimated_live_rows` et `estimated_dead_rows` additionnent `n_live_tup` et `n_dead_tup` des tables utilisateur. Ce sont des estimations PostgreSQL, non des décomptes exacts ; elles peuvent être retardées, évoluer après maintenance ou remise à zéro des statistiques, et varier pendant la collecte. Elles ne constituent pas une recommandation de maintenance.

`database_blocks_read` et `database_blocks_hit` proviennent de `pg_stat_database` pour la base courante. `database_block_hit_ratio` est la fraction hits/(lectures + hits), ou `null` si aucune observation ; zéro indique des lectures sans hit. Ces statistiques cumulées peuvent être retardées ou remises à zéro ; le ratio concerne le cache partagé PostgreSQL, pas le cache du système d’exploitation, et ne constitue pas une recommandation. La comparaison des compteurs signale les remises à zéro possibles et une continuité non vérifiée ; le ratio reçoit `cumulative_ratio_unverified` sans variation lorsque les deux valeurs sont présentes : une variation de ratio cumulé ne mesure pas le taux sur la période. Une valeur absente ou `null` donne `missing`, tandis que zéro est une valeur valide.

`database_temp_files` et `database_temp_bytes` proviennent de `temp_files` et `temp_bytes` de `pg_stat_database` pour la base courante. Ces compteurs cumulés peuvent être retardés ou remis à zéro ; ils ne représentent pas l'espace temporaire actuellement occupé. Les comparaisons signalent les remises à zéro possibles, une continuité non vérifiée et les champs absents des anciens rapports.

`database_deadlocks` compte les interblocages détectés dans la base courante selon `pg_stat_database`. Ce compteur cumulé peut être retardé ou remis à zéro ; il décrit des incidents passés, contrairement aux attentes de verrous observées au moment du rapport. Sa comparaison signale les remises à zéro possibles et la continuité non vérifiée ; les anciens rapports sans ce champ donnent `missing`.

`database_transactions_committed` et `database_transactions_rolled_back` correspondent à `xact_commit` et `xact_rollback` dans `pg_stat_database`. Ces compteurs cumulés peuvent être retardés ou remis à zéro ; la collecte elle-même peut contribuer aux statistiques. Pour des rapports de la même base et d'une période comparable, la comparaison fournit des différences avec `continuity_unverified`, signale les remises à zéro possibles et indique `missing` pour les anciens rapports. Aucun ratio n'est calculé.

`database_recovery_conflicts` correspond au compteur cumulé `conflicts` de `pg_stat_database` pour la base courante : requêtes annulées en raison de conflits avec la récupération sur un serveur standby. Il ne mesure pas les verrous actuels. Les statistiques peuvent être retardées ou réinitialisées ; la comparaison indique une continuité non vérifiée et signale les champs absents.

`database_checksum_failures` est le compteur cumulé PostgreSQL des échecs de checksum de pages détectés dans la base ou sur un objet partagé. Il vaut `null` si les checksums sont désactivés ; zéro ne prouve pas l’intégrité des données. Les statistiques peuvent être retardées ou réinitialisées. La comparaison signale les valeurs manquantes et la continuité non vérifiée.
