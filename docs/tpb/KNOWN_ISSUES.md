# Limites

Kapowarr ne stocke pas de champ issue_type. Un numéro calculé flottant ne permet pas de distinguer tous les suffixes. Les couvertures et fichiers multi-issues ne prouvent pas qu'une issue est extractible. La file persistée fournit une plage éventuelle, sans état temps réel du client.

Les fonctions non validées de ROADMAP.md restent indisponibles. Aucun essai sur données de production.

Le type secondaire est limité aux marqueurs Annual/Special en fin de titre de série ou au début du numéro, et à special_version pour les one-shots. Utiliser le CV en cas de doute. La comparaison NOCASE de SQLite couvre essentiellement l'ASCII. Une référence ayant disparu du catalogue reste visible par son CV mais doit être réimportée ou retirée avant modification.

Le contrôle local porte sur le chemin absolu, la racine, l'absence de lien symbolique, l'extension média, la lisibilité et la taille non nulle. La fiche distingue fichier individuel, partagé et appartenance enregistrée. Seul un contrôle de sources ou un assemblage ouvre et vérifie les archives. acquisition indique la couverture de la file SQLite (queued, none, unknown), sans certifier l'état du client.

Interface de création et d’assemblage manuels intégrée à la fiche principale de la série. Safari iPhone et les grandes bibliothèques restent à tester. L'éditeur charge les volumes via l'API native puis les issues de la série sélectionnée. La fiche dédiée et la recherche de couvertures restent à faire.

Les plages avec trous et les références Pullbox composées uniquement d'identifiants locaux ne sont pas devinées. Corriger le brouillon avec les identifiants ComicVine des issues. 500 livres, 500 membres par livre et 5 000 références par carte au maximum. Import limité à 4 Mio. Les couvertures distantes éventuelles restent des métadonnées sans téléchargement.

L'assemblage prend les CBZ/ZIP, CBR/RAR et CB7/7z non chiffrés avec images JPEG, PNG, GIF ou WebP et un éventuel ComicInfo.xml. Il refuse les fichiers annexes inconnus, les limites dépassées (64 Mio par page, 50 millions de pixels, 30 000 pages, 16 Gio, index 16 Mio, XML 1 Mio), les doubles sources individuelles, les cartes estimées et les archives partagées sans index Pullbox v1 prouvant les pages et les CV. La qualité des associations natives d'un fichier individuel reste déterminante.

Le dernier diagnostic peut vieillir. L'assemblage revérifie les fichiers. La publication réversible est décrite ci-dessous. Les CBZ de restitution sont normalisés. Les anciennes révisions restent sur disque avec leur index, sans nettoyage automatique. Après restauration d'une sauvegarde ou modification externe, revérifier les archives. Un changement d'attributs de fichier est distingué d'un changement de contenu par SHA-256. Une archive privée enregistrée réellement endommagée est conservée sous un nom de quarantaine avant réparation explicite à partir de sources vérifiées. Aucun écrasement d'une destination étrangère. Une archive manquante peut être reconstruite à partir des sources vérifiées. Les tests ciblent Linux et un seul processus Kapowarr par base.


Étape 6 : le lookup ISBN ne crée ni issues ni séries. Un titre non numéroté requiert des noms explicites de séries. Les candidats relevant d'autres runs, les références locales absentes, les contenus partiels ou impossibles à parser nécessitent une intervention manuelle. Les déclarations contradictoires sont présentées séparément, pas fusionnées; l'ordre du catalogue n'est pas nécessairement celui des pages imprimées. Google Books apporte des métadonnées seulement si le format n'est pas prouvé. Le moteur ISBN prend en charge les sources PRH et Open Library, pas toutes les bibliographies ni les index GCD/DC complémentaires. Aucun test réseau réel effectué. Les images proviennent de PRH ou d'une édition paperback exacte Open Library. La recherche sans ISBN utilise des titres exacts et reste soumise au choix manuel; les fournisseurs peuvent être incomplets ou indisponibles. Le remplacement d'une couverture sur un recueil assemblé vérifié crée une nouvelle révision en préservant toutes les pages d'issues et l'ancien fichier privé. Réparer un recueil endommagé avant de remplacer sa couverture. Le cache des aperçus est volatil (10 minutes, six candidats). Les JPEG validés et dédupliqués sont conservés dans SQLite, avec sauvegarde de la base; les images orphelines ne sont pas nettoyées automatiquement. Le JSON reste portable et ne contient pas les octets d'image. Safari iPhone n'a pas été validé.

Lecture RAR/7z via libarchive; le RAR4 solide utilise le binaire natif Linux amd64. Les archives chiffrées, certains formats RAR multiparties et PDF ne sont pas pris en charge. Les fichiers temporaires nécessitent assez d'espace disque; aucune conversion persistante des sources.

### Import d'archives Pullbox

Depuis le menu TPBs de la série, **Import Pullbox TPBs** inspecte les CBZ de son dossier et les fichiers nommés TPB*.cbz de sa racine de bibliothèque (250 candidats, 6 000 dossiers, 100 000 fichiers au maximum). Le recueil doit déclarer la série d'origine dans ComicInfo.xml, comporter un membre de la série via son identifiant ComicVine et un index Pullbox.json v1 complet avec des identifiants ComicVine uniques. Les ID internes Pullbox ne sont jamais interprétés comme des ID Kapowarr. Les recueil sans index, à contenu incomplet ou en conflit avec une définition existante ne sont pas devinés. Une carte candidate est créée puis la vérification complète est confiée au worker; en cas d'échec, elle reste non assemblée, avec le diagnostic. L'archive vérifiée est copiée intégralement dans le stockage TPB privé, sans déplacer ni effacer le fichier de bibliothèque. La restitution et la publication suivent le même mécanisme que les TPB locaux, décrit ci-dessous. Cette approche demande de l'espace disque supplémentaire.

### Publication réversible dans la bibliothèque
Les archives privées restent dans le répertoire tpb à côté de la base de données.
Après assemblage vérifié, un CBZ est publié dans le dossier natif de la série.
Les anciens assemblages privés peuvent être publiés via Publish to library ou
Assemble all. Chaque fichier individuel du volume parent correspondant exactement
au SHA-256 indexé est copié sans modification dans tpb/originals, vérifié et
journalisé avant d'être retiré de la bibliothèque. Les fichiers partagés,
les éditions différentes, les sources ambiguës et les originaux des autres
séries restent en place. Le désassemblage restaure les originaux exacts,
ou reconstruit des CBZ indexés si les originaux sont absents, avant de retirer
le TPB public. Les conflits de destination ne sont jamais écrasés.
Les archives Pullbox importées utilisent leur fichier public existant, et
la même restauration. Un membre sans série native reste disponible via
le téléchargement d'issue depuis l'archive vérifiée.
Les fichiers publiés sont associés aux issues natives et protégés contre les
renommages, conversions et suppressions ordinaires; désassembler avant de
déplacer ou supprimer une série liée. Le suivi Komga est laissé à son scan
de bibliothèque. Les archives et sauvegardes privées ne sont pas nettoyées
automatiquement. Prévoir de l'espace et sauvegarder la base ainsi que tpb/.
Aucune action n'est lancée automatiquement sur les anciens assemblages
au démarrage. Le bloc gris et les clignotements Safari doivent être validés
sur un iPhone réel.
