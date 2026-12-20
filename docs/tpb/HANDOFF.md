# Reprise

Travailler uniquement dans CharlesD61994/Kapowarr sur feature/tpb-integration. Aucun push vers main, Pullbox ou Tankarr. Ne jamais monter la bibliothèque de production. Voir ARCHITECTURE.md, PORTING_MAP.md et ROADMAP.md.

## Audit

Base c191dda. Les 14 tests natifs passent sur Python 3.12. Les références et incompatibilités sont documentées. Prochaine action, créer et tester le schéma SQLite isolé avant toute résolution. Retrouver les changements exacts par git log --stat feature/tpb-integration.

## Stockage

backend/internals/db.py installe le schéma de backend/features/tpb/books.py après les migrations. Les identifiants locaux des séries ne sont pas persistés. save_book utilise un savepoint pour éviter que close_db valide une édition partielle. 4 tests ciblés, 18 au total. Prochain travail, lire les associations natives par issue CV et exposer la création avec aperçu.

## API multisérie

backend/features/tpb/library.py et service.py alimentent frontend/tpb.py enregistré dans frontend/api.py. 27 tests réussis dont 13 TPB. La création ne produit aucun fichier. Prochaine action, brancher le parcours manuel sur la fiche native, avant l'éditeur complet et les opérations d'archives.
