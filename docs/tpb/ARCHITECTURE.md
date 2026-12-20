# Kapowarr TPB

## Frontières

La base de départ est Kapowarr 1.3.2, commit c191dda6617929c81292483a8cc07f631111dae2. Seule la branche feature/tpb-integration du fork CharlesD61994 reçoit les changements. Les deux autres dépôts sont consultés en lecture seule.

Kapowarr garde la responsabilité des séries (volumes), issues, fichiers, associations, scans, imports, tâches et téléchargements. SpecialVersion.TPB décrit déjà un type de volume natif. Un recueil composé par l’utilisateur est un autre objet. Il ne crée aucun volume, aucune issue et aucune tâche native.

Les services sous backend/features/tpb utilisent le curseur SQLite de la requête Flask. Les tables tpb_* sont initialisées après les migrations natives, dans la base sauvegardée par Kapowarr. Les prochaines évolutions auront leurs propres migrations transactionnelles. Aucune session SQLAlchemy, application FastAPI, file de téléchargement ou seconde bibliothèque.

## Identité et disponibilité

Le recueil est rattaché à une série par son identifiant ComicVine. Sa clé locale reste stable quand le titre, l’ordre ou le numéro de tome facultatif change. Chaque membre ordonné référence l'identifiant ComicVine unique de l'issue. La suppression native d'une série ne doit ni bloquer ni détruire la définition. Une réimportation avec d'autres clés locales doit la retrouver.

À l'entrée, privilégier la référence ComicVine. Un identifiant fourni et introuvable interdit une substitution. Pour une référence textuelle exiger la série exacte, l'année de lancement, le numéro textuel et le type. Refuser les ambiguïtés. Les identifiants locaux Pullbox ne sont jamais des identifiants locaux Kapowarr.

Pour chaque lecture résoudre globalement issues → issues_files → files avec la racine de la série de chaque issue. Vérifier le fichier physique. Ne jamais déduire la possession de monitored, de la file ou d'une simple définition de recueil. Distinguer un fichier partagé, qui peut nécessiter un index de pages, d'une source individuelle. Revalider au moment de l'assemblage. Les requêtes ne renvoient pas les chemins.

## Écritures et sécurité prévues

Prévisualiser avant validation. Garder les écritures SQLite courtes et atomiques, sans réseau ni calcul d'archive sous verrou. Une révision empêche de perdre les corrections concurrentes. Les futurs travaux lourds auront un exécuteur TPB borné et des intentions persistées, avec reprise idempotente après interruption. Legacy et conservation de toutes les sources par défaut.

Pour l'assemblage, travailler hors des racines scannées, contrôler liens, limites, noms, pages et métadonnées. Utiliser un fichier temporaire exclusif, synchroniser le fichier puis le répertoire, publier sans écrasement. Vérifier sur la destination l'empreinte, l'index Pullbox.json, la couverture et la possibilité de relire chaque issue avant d'inscrire durablement les appartenances. Une appartenance vérifiée pourra fournir des pages à plusieurs autres recueils, même sans fichier individuel. Aucune suppression avant publication, validation, journal durable et preuve de restauration. La migration commencera par une simulation sans écriture, même pour un index existant. Komga sera une projection facultative après publication réussie.

## API manuelle

Toutes les routes utilisent l'authentification API Kapowarr. Sous /api/volumes/{id}/tpbs, GET liste les livres, POST /preview résout sans écriture, POST crée, GET /{book_id} relit et PUT /{book_id} remplace avec revision obligatoire (409 en cas de conflit). Le parent est un identifiant local Kapowarr. Exemple synthétique de corps de requête pour un catalogue de test uniquement.

```json
{"title":"Crossroads","issues":[{"comicvine_id":501},{"series_name":"Action Comics","year":2016,"number":"1","kind":"issue"}]}
```

volume et isbn sont facultatifs. Le champ issues à l'entrée accepte des références CV ou les quatre champs de rapprochement exact. Une référence CV explicite prime. La validation exige une issue déjà cataloguée, même quand son fichier manque. Lors d'une modification, renvoyer seulement les références, les champs éditables et la révision. Chaque lecture donne le détail actuel et les compteurs owned_count (avec fichiers partagés) et individual_count (au moins une association individuelle). Ces compteurs ne certifient pas le contenu des archives.

## Book Boundaries

Sous /api/volumes/{id}/tpbs/boundaries, GET exporte {"books":[...]}. POST reçoit cet objet ou une liste et renvoie un aperçu avec token. PUT reçoit {"map":...,"token":"..."} et remplace toute la liste de cette série après relecture. Un jeton périmé entraîne un 409. Les livres absents sont explicitement indiqués avant validation. Les fichiers natifs restent intacts.

Exemple de plage locale, {"books":[{"title":"First Light","volume":1,"issue_range":[1,4]}]}. Les deux bornes sont incluses. Les numéros entiers réguliers doivent exister sans ambiguïté dans la série sélectionnée. L'export utilise toujours des listes ordonnées de références ComicVine. Un CV explicite absent du catalogue reste en attente. Les book_id de Pullbox sont distincts des id Kapowarr. La table additionnelle tpb_details garde position et métadonnées bibliographiques sans remplacer les associations natives. Les anciennes définitions restent lisibles.
