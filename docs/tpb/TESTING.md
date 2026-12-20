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
