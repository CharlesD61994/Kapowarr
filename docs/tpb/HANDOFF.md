# Reprise

Travailler uniquement dans CharlesD61994/Kapowarr sur feature/tpb-integration. Aucun push vers main, Pullbox ou Tankarr. Ne jamais monter la bibliothèque de production. Voir ARCHITECTURE.md, PORTING_MAP.md et ROADMAP.md.

## Audit

Base c191dda. Les 14 tests natifs passent sur Python 3.12. Les références et incompatibilités sont documentées. Prochaine action, créer et tester le schéma SQLite isolé avant toute résolution. Retrouver les changements exacts par git log --stat feature/tpb-integration.

## Stockage

backend/internals/db.py installe le schéma de backend/features/tpb/books.py après les migrations. Les identifiants locaux des séries ne sont pas persistés. save_book utilise un savepoint pour éviter que close_db valide une édition partielle. 4 tests ciblés, 18 au total. Prochain travail, lire les associations natives par issue CV et exposer la création avec aperçu.

## API multisérie

backend/features/tpb/library.py et service.py alimentent frontend/tpb.py enregistré dans frontend/api.py. 27 tests réussis dont 13 TPB. La création ne produit aucun fichier. Prochaine action, brancher le parcours manuel sur la fiche native, avant l'éditeur complet et les opérations d'archives.

## Parcours de création

frontend/templates/tpb.html, frontend/static/{css/tpb.css,js/tpb.js} et les deux points d'entrée view_volume permettent Issues → TPBs → Add TPB → sélection de plusieurs séries → Preview → Save TPB. Test tests/browser/tpb_smoke.py réussi à 390 et 1280 px dans Chromium. Suite, automatiser la livraison, puis reprendre les Boundaries.

## Livraison

Voir DEPLOYMENT.md. .github/workflows/tpb-dev.yml, .github/scripts/, Dockerfile, .dockerignore et l'écran Status couvrent le build et la promotion GHCR. 27 tests passés dans l'image locale et validation du Compose. Confirmer le run du dernier SHA dans GitHub Actions avant d'utiliser dev. Le webhook est désactivé par défaut. Aucun déploiement Coolify effectué.

Prochaine étape fonctionnelle, Boundaries et JSON Pullbox. Préserver book_id et les champs bibliographiques de P, rejeter les anciennes références locales sans preuve, prévisualiser les conflits de séries et tester l'aller-retour avant toute opération sur les archives.

## Étape 4 validée

Depuis TPBs, Boundaries édite la liste de lecture de la série. Ajouter une plage inclusive ou modifier le JSON, vérifier les ajouts, changements et retraits, puis confirmer. Import JSON et Export JSON utilisent le format Pullbox. Les anciennes clés locales sans CV exigent une correction. backend/features/tpb/boundaries.py et books.py, frontend/tpb.py, templates/tpb.html, static/js/tpb.js et static/css/tpb.css portent le changement. 31 tests Python réussis, parcours Chromium à 390 et 1280 px réussi, y compris export, ajout de plage et réimport. Prochaine étape, produire des CBZ réversibles en dehors des racines natives.

## Étape 5 validée localement

Étape 4 poussée dans d1b7ef5, workflow 50642310605 réussi. Le parcours de la fiche continue par Check sources → Assemble ou Assemble all → Download TPB → Disassemble → Download issue. Les opérations sont asynchrones. Les originaux restent à leur place. Dans Docker, les nouveaux fichiers se trouvent sous /app/db/tpb. Sauvegarder ce dossier avec SQLite.

Nouveaux services archive.py, storage.py et worker.py dans backend/features/tpb. Les adaptations de books.py, boundaries.py, library.py et service.py intègrent stockage, surveillance des révisions et résolution. Kapowarr.py reprend les tâches au démarrage. frontend/tpb.py et les composants TPB affichent les résultats individuels et le lot. Pillow est ajouté dans requirements.txt. Voir TESTING.md pour les 45 tests, dont 14 spécifiques à l'assemblage et le parcours Chromium supplémentaire. Les essais d'interruption simulent la reprise, sans suppression des fichiers de bibliothèque.

Arrêt demandé après les étapes 4 et 5. Aucune activation en production, aucun travail sur la découverte, les couvertures ou Komga. Lors d'une prochaine mission, vérifier le dernier run de la branche et lire KNOWN_ISSUES.md avant l'étape 6.
