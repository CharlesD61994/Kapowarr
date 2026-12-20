# Carte de portage

Les tableaux distinguent les sources examinées des portages effectifs, consignés en fin de document. Les SHA désignent les instantanés examinés. Conserver les en-têtes et l'attribution des extraits adaptés.

| Référence | Branche | Commit | Licence et attribution |
|---|---|---|---|
| Casvt/Kapowarr via CharlesD61994/Kapowarr | feature/tpb-integration initiale | c191dda6617929c81292483a8cc07f631111dae2 | LICENSE GPL v3, Cas van Tijn et contributeurs |
| CharlesD61994/Pullbox (P) | feature/tpb-assembly | edb3ca820d9cd24dd01602c1bb67d13cae1b4882 | GPL-3.0-or-later, Adam et contributeurs |
| CharlesD61994/tankarr (O) | feature/official-cbz-covers | e55271f1058261cc4cf18c598c14cada1ef3139e | GPL-3.0-only, Vitoronzo De Francesco et contributeurs |
| tankarr (C) | feature/portable-covers | 132bb6271b0e31f1ea10b8840cbfd61722f79e22 | idem |
| tankarr (G) | feature/prologue-book-map | 9b479e6d9809f746ee03e6bcb25b32528864b4bc | idem |
| tankarr (B) | feature/clean-portable-books | a67e138a0f3ad22f6035bbb68b424d405cb790aa | idem |

Vérification par LICENSE et pyproject.toml. Distribuer les adaptations sous GPL v3 avec le code source correspondant. Les droits des couvertures et les conditions des fournisseurs restent à vérifier indépendamment.

## Pullbox

Comparaison de ff8ebd54381121fbb6e2bfe3bc0db3f2a770c917 (main, ancêtre) à P par git diff --shortstat et --name-status. 72 commits, 125 fichiers, 18 456 ajouts, 99 suppressions. Les changements transversaux aux imports, téléchargements, migrations Alembic, fournisseur MEGA et ordonnanceur ne sont pas transférables en bloc. Pullbox cible Python 3.12+, Pydantic et SQLAlchemy asynchrone. Kapowarr accepte Python 3.8+, avec Flask, sqlite3 et unittest.

Chemins relatifs à src/pullbox/services/tpb/ sauf indication contraire.

| Fichier P | Fonction à conserver et adaptation |
|---|---|
| maps.py | Book, Ref, Draft, isbn_checksum, reference_indexes, pending_match, valid_individual_file, assembly_blockers. Résoudre vers les CV natifs, rejeter les correspondances ambiguës et séparer la file de la possession. |
| series_identity.py | split_title et child_kind pour propositions. Le nom simplifié perd de la ponctuation, exiger année et identité exacte pour validation. |
| ownership.py | membership, valid_manifest, verified_sources, recovered_source. Refaire les jointures avec le journal local, ne jamais enregistrer un fichier fictif. |
| archive.py | Portage prioritaire de assemble, index_bytes, verify_disassembly, CollectedIssue, recover_issue. Adapter ArchiveReader, Pillow, limites, ComicInfo et chemins. Rendre l'index obligatoire même hors in_place. |
| transfer.py | preview, stage, bind_publication, restore_sources, refresh_published. Adapter journal, contrôles de concurrence et publication sans retrait initial. |
| series_transfer.py | preview/apply par lot, revalider le jeton et les sources. |
| publication.py | projection, prepare, publish, retire, sync_reader. Arbre de lecture séparé puis modes legacy/issues/tpbs/latest. |
| scan_guard.py | reserved_paths uniquement si publication future dans une racine native. |
| parking.py | Stockage privé des orphelins en mode TPBs Only à différer. |
| automatic.py | apply_pending et reconcile après redémarrage, activation explicite. |
| worker.py | snapshot, import_notifications, cycle. Remplacer les sessions et signaux Pullbox par un exécuteur isolé après commit. |
| maintenance.py | runtime_lease pour éviter deux écrivains. |
| maintenance_cli.py | require_idle avant restauration hors ligne. Ne pas reprendre le démarrage Pullbox. |
| acquisition.py | resolve_pending comme référence. Aucune création de cible ou file parallèle. |
| discovery.py | proposal_id, rejected_candidate, overlap_details, merge_reading_order. Protéger les corrections, soumettre les conflits et les éditions alternatives à validation. |
| discovery_sources.py | parse_contents, parse_dc_contents, wiki_products. Conserver les preuves, ne pas valider un titre seul ou une plage supposée. |
| catalog_scan.py | Scan, pack/unpack, lookup_isbn. Points de reprise, budget réseau et temporisation hors requête. |
| isbn.py | edition_match et codes pour l'édition physique. Séparer une piste d'une preuve. |
| covers.py | allowed, fetch, proof, same_art. Conserver l'art existant et borner les réponses. |
| komga_metadata.py | remote_path, review, patch_for et apply_action. Correspondance exacte de bibliothèque et aperçu avant écriture. |
| src/pullbox/models/tpb.py | TPBPlan et TPBState. Normaliser les membres ordonnés et versionner les écritures SQLite. |
| src/pullbox/api/v1/tpb.py | shelf, boundaries, lookup_local_boundary_issue, lookup_boundary_isbn, actions. Reprendre l'authentification et les enveloppes Flask natives. |
| src/pullbox/ui/static/js/tpb.js | tpbShelf, tpbIssueRange et gestion du brouillon. Remplacer Alpine et le client HTTP par le DOM et les helpers natifs. |
| src/pullbox/ui/static/css/tpb-shelf.css | Disposition des cartes et adaptation mobile, isoler les classes. |
| ui/templates/pages/series_detail.html | Insérer les deux vues dans view_volume.html. |
| ui/templates/partials/tpb_shelf.html | Séparer propositions et livres approuvés. |
| ui/templates/partials/tpb_editor.html | Ordre, aperçu, modifications non enregistrées. |
| ui/templates/partials/tpb_metadata.html | Revue des différences Komga. |
| ui/templates/partials/tpb_modes.html | Sélecteur de projection. |
| ui/templates/partials/tpb_settings.html | Options désactivées initialement. |
| tests/integration/test_tpb_assembly.py | Adapter cross_series, stale_skip, wrong_run, restart, collision, corrupt_tpb à unittest et SQLite temporaire. |
| tests/e2e/test_tpb_shelf.py | Scénarios mobile et bureau sur la fiche série. |
| tests/ui/test_tpb_controls.cjs | Transposer comportement des contrôles et états d'attente au DOM natif. |
| tests/unit/test_tpb_container.py | Remplacer les vérifications d'image Pullbox par un test du conteneur Kapowarr. |

Les chemins ui/ sont relatifs à src/pullbox/. Le contrat d'échange est illustré dans docs/tpb/example.json de P.

## Tankarr

G est un ancêtre de O à 16 commits d'écart. Les dix fichiers ciblés y ont les mêmes blobs ou les mêmes absences. C et O divergent de 40 et 115 commits respectivement. B contient un export de frontières dans le frontend. Les trois fichiers cover_search, cover_routes et publication existent uniquement dans C parmi ces quatre branches. Python 3.12+, modèles manga, React et services spécifiques à Tankarr excluent un remplacement direct.

| Chemin | Choix et justification |
|---|---|
| tankarr/assemble.py | O pour _open_library_file, _image_members et _file_snapshot, C pour les contrôles de couverture. Ne pas reprendre le recyclage des chapitres. |
| tankarr/archive.py | O pour validate_cbz, publish_without_overwrite, fsync_directory et stage_volume_cover. Recalculer l'index Pullbox si les pages changent. |
| tankarr/assembly_provenance.py | O pour proven_assembly, empreinte de définition et sources, remplacer chapter_ids par identités CV. |
| tankarr/cover_search.py | C pour validate_editions, inspect_image, Catalogue, TIFF HD PRH et délai de reprise. Adapter la limite à l'anglais et les dépendances Pillow/httpx. |
| tankarr/cover_routes.py | C pour le flux Covers, réécrire les routes avec auth Kapowarr. |
| tankarr/chapter_map.py | G/O pour ordered_book_chapters et cas de prologue. Ne jamais imposer un tri numérique aux crossovers. |
| tankarr/operator_map.py | O pour StaleChapterMap, prévisualisation avec contrôle de révision. |
| tankarr/comicinfo.py | O pour cover_comic_info et refresh_book_info, conserver les XML originaux par issue. |
| tankarr/publication.py | C pour install_events et enqueue. Garder un seul journal dans Kapowarr. |
| tankarr/komga.py | Identique dans les quatre branches, KomgaClient pour la réconciliation, compléter par les protections de P. |
| frontend/src/components/ChapterMapEditor.tsx | B pour l'export réimportable. Adapter le format aux références de P. |
| frontend/src/components/SeriesUnitGroups.tsx | B et O pour présentation livre/chapitres, remplacer les chapitres par les issues. |
| tests/test_archive.py, tests/test_assembly_provenance.py | C pour installation atomique, corruption et provenance. |
| tests/test_cover_discovery.py, tests/test_cover_network.py | C pour ISBN contradictoires, hôtes autorisés, limites et redirections. |
| tests/test_volume_cover.py | O pour intégration et remplacement sans perte. |
| tests/test_operator_chapter_map.py, tests/test_publication.py, tests/test_komga.py | C pour conflits, redémarrage et synchronisation. |
| .github/workflows/docker.yml | O pour GHCR, cache, tags SHA et exclusion mutuelle. Restreindre la cible à la branche dédiée. |

## Portages effectifs

* backend/features/tpb/books.py adapte le modèle de P et porte Book.isbn_checksum (maps.py) sans Pydantic. Deux tables normalisées, références CV et révision par recueil. Tests dans tests/Tbackend/features/tpb_books.py.
* backend/features/tpb/library.py adapte catalog, pending_match, valid_individual_file et acquisition_labels de P aux jointures natives. backend/features/tpb/service.py et frontend/tpb.py couvrent l'aperçu et la gestion manuelle. tests/Tbackend/features/tpb_library.py transpose les scénarios cross_series et stale_skip, sans les modèles asynchrones.
* .github/workflows/tpb-dev.yml reprend de O les versions épinglées de checkout, login, Buildx et build-push et le cache gha. Flux propre au fork avec test hors réseau, SHA conservé, contrôle de branche et promotion dev. Le Dockerfile monte les outils Rust pendant la construction au lieu de copier plusieurs arborescences système.
* Étape 4. boundaries.py porte digest, stable_id, les limites et contrôles de maps.resolve de P et la vérification du résultat de operator_map.py de O. frontend/static/js/tpb.js reprend le contrat de tpbShelf.importJSON et exportJSON. Adaptations, références CV portables, révision calculée sur la série, stockage de l'ordre et des métadonnées dans tpb_details. Scénarios de test de plages et de concurrence adaptés de P.
* Étape 5. backend/features/tpb/archive.py reprend index_bytes, read_page et issue_xml de P et adapte stamp, temporary, assemble, verify_disassembly, metadata et recover_issue au standard zipfile, avec Pillow pour le décodage. Traversée des fichiers par descripteurs, tri naturel, contrôles de membres et synchronisation des répertoires adaptés de assemble.py et archive.py de O. L'installation idempotente utilise le lien physique sans écrasement. storage.py et worker.py portent les principes de ownership.py et worker.py de P avec des tables SQLite dédiées. Aucune reprise de la suppression de sources ni de la file native.
* tests/Tbackend/features/tpb_assembly.py transpose notamment les scénarios de P de conservation multisérie, index incomplet, utilisation d'un recueil existant, transfert interrompu et restauration sans écrasement. Les cas de provenance, liens et mutation des fichiers reprennent les contrôles des tests archive et assemble de Tankarr.

* Étape 6. catalog.py adapte Page, parse_contents, collected_lines, parse_product, open_edition et lookup_isbn du snapshot P. Les appels sont limités à l'ISBN fourni et aux fournisseurs autorisés. Aucun moteur de découverte global. Le choix de run local et la validation du brouillon remplacent l'admission automatique. covers.py adapte inspect_image et public_distributor_preview de C (TIFF / JPEG, dimensions, aperçu puis choix), SQLite déduplique le JPEG par SHA, archive.py réserve la page de couverture hors des offsets des issues. Les tests tpb_catalog.py couvrent édition exacte, ambiguïtés, références absentes, réponses non valides, aperçu, révisions et aller-retour CBZ.

* Couvertures : adaptation de la recherche de Tankarr (ISBN précis, TIFF PRH et repli Open Library, redirections d'images bornées, choix manuel et dimensions réelles) aux définitions et révisions TPB. Le moteur garde les propositions bibliographiques distinctes des boundaries. Le stockage vérifie l'empreinte lors d'un changement de signature système; la réparation et le remplacement d'art restent des tâches isolées avec provenance et conservation des originaux.
