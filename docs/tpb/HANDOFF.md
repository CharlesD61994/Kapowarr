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


## Étape 6 — ISBN et couvertures

Boundaries → Find by ISBN accepte ISBN-10 ou ISBN-13 (checksum). Recherche ciblée chez PRH, repli Open Library / Google Books. Les déclarations explicites sont présentées en ordre de source, avec choix du run local en cas d'ambiguïté et confirmation manuelle. Un ISBN sans numéro de volume est valide. Add to draft propose une position d'après les numéros de la série principale; Up / Down et Preview boundaries / Confirm restent obligatoires. Aucun élargissement de titre ni création d'issue. Les notices de fournisseurs restent repliées.

Sur un livre non assemblé (ou désassemblé) ayant un ISBN : Find official cover → aperçu et dimensions → Use this cover ou Keep existing cover. Le TIFF PRH peut être converti en JPEG sans agrandissement. La couverture sélectionnée est dédupliquée par SHA dans SQLite, liée à l'ISBN et à la révision. Elle reste la première page du CBZ, hors des plages issues de Pullbox.json; désassemblage restitue les pages originales sans cet ajout. Un nouvel ISBN ne réutilise pas automatiquement l'art de l'ancienne édition. Aucun téléchargement d'issue ni changement des fichiers natifs.

10 nouveaux tests unitaires hors réseau réussis localement (Python 3.13, Pillow système), vérification syntaxe Python/JS. Le parcours navigateur est étendu à l'ISBN et à la sélection de couverture. Vérifier le workflow GHCR avant installation. L'environnement local partiel n'a pas Flask ni Playwright. Les sources réelles, Safari iPhone, le catalogue externe complet et les cas de divergences imprimées restent à valider. Prochaines étapes : fiche/édition complète, découverte automatique bornée, puis mode publication, Komga et migration.


## Correctif d'intégration — archives et vue principale

La fiche native affiche désormais les cartes TPB dans l'ordre du shelf, suivies des issues non regroupées. Plus d'onglet séparé. Avant assemblage, les issues sont repliées; le chevron les affiche dans l'ordre du recueil. Assemble et Check sources sont sur la carte. Après assemblage vérifié, le chevron et la liste disparaissent; Disassemble les restaure. Les lignes natives regroupées restent dans le DOM pour la mise à jour des statuts mais ne sont pas affichées en double. Boundaries, JSON, ISBN et couvertures restent accessibles sur la fiche.

archive.py accepte CBZ/ZIP, CBR/RAR et CB7/7z d'après la signature réelle. Les archives RAR/7z sont lues dans un ZIP temporaire privé; le RAR4 solide utilise le lecteur RAR fourni par Kapowarr sur Linux amd64 après validation des entrées. Le fichier source n'est jamais converti ou modifié. Diagnostics distincts pour extension, taille et signature. Dépendances libarchive-c, rarfile et libarchive13 dans Docker. Tests réels RAR4/RAR5, 7z, ZIP nommé CBR, assemblage et intégrité des originaux.

Le stockage reste privé (/app/db/tpb), pas de publication Komga ni de modification des fichiers natifs. Le test navigateur couvre la carte repliable puis assemblée; vérifier le workflow avant de redéployer. Safari iPhone, les archives réelles de la bibliothèque et leurs formats restent à valider sur le serveur utilisateur.

## Présentation des cartes (maquette approuvée)
 
Cartes TPB plus hautes, couverture réservée en ratio 2:3 (88–136 px hors très petits écrans), badge TPB/OWNED/MISSING, actions compactes et thème Kapowarr natif clair/sombre. Si aucune couverture officielle n'a été validée, le cadre indique No cover; aucune image n'est inventée ni remplacée. Menu ⋯ : Check sources, Edit, Find official cover, Disassemble selon l'état. Assemble reste visible quand toutes les issues sont possédées. Le menu général conserve Import JSON, Export JSON et Assemble all. Les issues non regroupées deviennent des cartes via CSS avec les mêmes éléments natifs, boutons et événements de suivi; l'auto-recherche et le menu de recherche manuelle/conversion restent disponibles. La flèche de détail est absente des TPB assemblés.

La loupe d'un recueil incomplet demande au moteur natif de rechercher uniquement les issues manquantes surveillées (issue et série) et déjà résolues, sans téléchargement en cours connu, avec leurs vrais identifiants de série et d'issue. Relecture du shelf et de la file de tâches avant envoi, exclusion des tâches identiques connues; aucune modification de la surveillance, aucune recherche pour une référence non résolue, non surveillée ou une carte estimée. Les fichiers de production, le moteur de téléchargement et le stockage d'assemblage restent inchangés. Le test navigateur simule les demandes de recherche et vérifie le menu, les cartes, le multi-série, le thème et la largeur.

## Couvertures et stabilité des archives

Find official cover fonctionne avec ou sans ISBN. Le titre exact du recueil (numéroté ou non), sa série et ses références permettent de filtrer les ISBN paperback proposés par PRH, Google Books et Open Library. L'utilisateur confirme l'aperçu, ou fournit l'ISBN exact. L'image provient de PRH (TIFF/JPEG) ou d'une édition Open Library confirmée; affichage des dimensions, pas d'agrandissement. Find all missing covers, dans le menu général, enchaîne les recueils sans couverture, avec confirmation ou refus individuel. Les couvertures déjà choisies sont conservées. La modification d'une couverture sur un recueil assemblé valide crée une nouvelle révision via une tâche persistée, sans changer les pages sources ou leur ordre. Les anciennes archives privées restent disponibles.

Le statut assemblé/owned dépend du contenu vérifié, pas uniquement du ctime/inode. Le script Docker ne réapplique plus inutilement chown aux fichiers au bon propriétaire. Si le contenu diffère réellement, Repair archive reconstruit sur sources vérifiées et préserve les anciens octets en quarantaine; les fichiers d'origine restent intacts. Pas de réparation silencieuse. Pas de publication Komga. Tests unitaires synthétiques hors réseau; le parcours navigateur est étendu à la couverture sans ISBN et au remplacement assemblé. Vérifier les Actions avant de redéployer. Le VPS, Safari iPhone et les fournisseurs réels restent à valider.

## Découverte conservatrice et recherche multisérie

La découverte automatique (Discover / Find TPBs) a été retirée de l'interface et de l'API. L'ajout par ISBN, la recherche de couvertures et l'import JSON restent disponibles. Les anciennes définitions et archives ne sont pas modifiées.
 
La bibliothèque masque par défaut les séries de 1–2 issues entièrement incorporées dans des TPB publiés d'autres séries, sauf si elles ont des fichiers indépendants. Le filtre « Include collected specials » permet de les afficher. Les issues non classées peuvent être triées par numéro croissant ou décroissant.

Dans Settings → Metadata, activer « Wednesday refresh » pour forcer la mise à jour toutes les heures le mercredi (00:00–23:00) à l'heure du Québec. Le suivi des numéros requis des TPB s'effectue trois fois par jour (00:15, 08:15, 16:15, heure du Québec). Les horaires sont modifiables dans System → Tasks. Pour Komga, configurer l'URL, la clé API administrateur, le nom/ID de la bibliothèque Comics et la racine Kapowarr correspondante, puis activer la synchronisation. « Synchronize existing TPBs » enfile les recueils existants. Les changements physiques déclenchent un scan; le rapprochement ultérieur utilise les chemins exacts et verrouille les vrais numéros. Activer le vidage de la corbeille après scan sur la bibliothèque Comics dans Komga. Une erreur de synchronisation n'annule jamais une publication valide; la file persistante réessaie.

La loupe individuelle des issues manquantes ouvre la recherche manuelle native avec les identifiants de leur vraie série, y compris non surveillées; la loupe du recueil conserve l'auto-recherche des seules issues surveillées et résolues. Les autres ouvrent le détail pour une recherche individuelle. La bibliothèque globale et les archives privées vérifiées restent la source Owned. Les tests API hors réseau couvrent les générations, le rejet, les correspondances et leurs changements. Les fournisseurs réels et Safari restent à vérifier. Pas de modifications de main, de la bibliothèque ni de publication Komga.
