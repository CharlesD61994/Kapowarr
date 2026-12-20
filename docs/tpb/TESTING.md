# Validation locale

Depuis une copie de développement sans base de production, Python 3.12 sous Linux.

```sh
python -m venv /tmp/kapowarr-test
. /tmp/kapowarr-test/bin/activate
python -m pip install -r requirements.txt
mkdir -p db
python -m unittest discover -s tests -p '*.py'
```

Base c191dda avant modifications, 14 tests réussis. Fixtures TPB à créer dans un répertoire temporaire. Ne jamais fournir une racine de production. Pour reproduire l'audit, comparer les SHA de PORTING_MAP.md par git diff --name-status et git ls-tree -r.

Étape 2, `python -m unittest discover -s tests -p 'tpb*.py'` réussit 4 tests, suite complète 18. Double appel à setup_db dans deux contextes Flask avec un même dossier temporaire vérifié séparément. Les tests couvrent la révision, le partage interlivres, les ISBN, le redémarrage du schéma et l'annulation d'un remplacement interrompu.

Étape 3, 13 tests TPB et 27 au total. Scénarios sur trois racines temporaires, dont Superman et deux lancements d'Action Comics. Test de la route Flask avec les décorateurs natifs, clé et curseur de test substitués. Les archives synthétiques servent au contrôle de présence uniquement. Cas vérifiés, absence de modification des fichiers et lignes natives, désactivation de la surveillance, file active, fichiers vides/partagés/hors racine, lien symbolique, doublon, réimportation, révision et authentification.

Parcours navigateur hors ligne, testé dans Chromium à 390 et 1280 px. Installer Playwright dans un environnement de test avec Chromium système ou `python -m playwright install chromium`. Exécuter `PYTHONPATH=. python tests/browser/tpb_smoke.py` à la racine. Les requêtes passent par le client Flask local et une base temporaire. Socket.IO, couvertures et notifications sont simulés ou bloqués. Création, aperçu, réorganisation, sauvegarde, largeur du panneau et retour aux issues sont vérifiés.

Livraison vérifiée localement avec actionlint 1.7.9, docker compose config -q sur l'extrait de DEPLOYMENT.md et les commandes suivantes.

```sh
bash .github/scripts/test-tpb-publish.sh
docker build --build-arg KAPOWARR_COMMIT=smoke-test -t kapowarr-tpb:local-test .
docker run --rm -i --network none kapowarr-tpb:local-test python - smoke-test < .github/scripts/tpb-image.py
docker run --rm --network none -v "$PWD/tests:/app/tests:ro" kapowarr-tpb:local-test python -m unittest discover -s tests -p '*.py'
```

Le constructeur de développement utilise un proxy TLS. Ajouter dans cet environnement l'option de build `--secret id=build_ca,src=/etc/ssl/certs/ca-certificates.crt` pour monter les autorités publiques pendant pip wheel. Résultat du test dans l'image Python 3.13, V1.3.2 smoke-test et 27 tests réussis. Les simulations hors ligne couvrent publication initiale, ancien commit, réexécution et refus d'accès. Elles ne confirment pas les permissions GitHub.

Étape 4. Suite complète de 31 tests réussie, dont quatre scénarios dans tests/Tbackend/features/tpb_boundaries.py. Vérifications des plages, de l'ordre de lecture, de l'aller-retour bibliographique, des références étrangères, des aperçus obsolètes et d'un abandon SQL simulé. Parcours de tests/browser/tpb_smoke.py réussi à 390 et 1280 px, avec export sur disque temporaire et réimport.

Étape 5. Installer à nouveau requirements.txt pour Pillow. Les commandes de base restent les mêmes. Exécuter aussi `python -m unittest discover -s tests -p 'tpb_assembly.py'` et le test Chromium hors ligne. 14 tests d'assemblage, 45 au total. Les PNG synthétiques de couleurs différentes permettent de comparer les octets dans l'ordre de lecture puis après restauration. Parmi les cas couverts figurent les dossiers et séries distincts non surveillés, une archive partagée avec et sans index, le chevauchement, un fichier relié par deux noms, la corruption, les collisions, les plages estimées et les changements d'association. Les interruptions sont simulées après installation et pendant une restauration partielle. Le parcours Chromium à 390 et 1280 px contrôle les sources, lance le lot et vérifie les liens de téléchargement après désassemblage. Aucune bibliothèque réelle.
