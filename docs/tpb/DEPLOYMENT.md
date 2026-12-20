# Livraison de Kapowarr TPB sur Coolify

## Première configuration

Créer une **ressource de test** Docker Compose sur une machine Linux amd64. Aucun montage de production, aucune base partagée avec une autre instance. Configuration à enregistrer une fois dans Coolify, indépendante du compose amont.

```yaml
services:
  kapowarr-tpb:
    image: ghcr.io/charlesd61994/kapowarr-tpb:dev
    pull_policy: always
    restart: unless-stopped
    environment:
      PUID: "1000"
      PGID: "1000"
      TZ: Etc/UTC
    expose:
      - "5656"
    volumes:
      - tpb-test-db:/app/db
      - tpb-test-temp:/app/temp_downloads
      - tpb-test-comics:/comics
volumes:
  tpb-test-db:
  tpb-test-temp:
  tpb-test-comics:
```

Adapter UID et GID à l'hôte. Préparer les droits d'écriture du volume vierge /comics pour cet utilisateur. L'entrypoint ajuste les répertoires internes, pas /comics. Configurer le routage privé vers le port 5656 et protéger l'accès avant d'exposer le service. Utiliser uniquement des copies de test. Le chemin /app/db contient la configuration et la base SQLite.

Activer GitHub Actions sur le fork et autoriser l'écriture de packages pour le job image. Si le package existe déjà, accorder au dépôt le droit d'écriture dans ses paramètres GHCR. Le workflow utilise le GITHUB_TOKEN éphémère. Pour une image privée, configurer l'accès de lecture GHCR du serveur Coolify hors du Compose avec un compte limité à la lecture des packages. Attendre un premier workflow réussi avant le premier déploiement.

## Mises à jour

Le workflow .github/workflows/tpb-dev.yml se déclenche sur un push vers feature/tpb-integration. Les tests Python, le parcours Chromium et les tests de promotion précèdent le build Buildx avec cache gha. Un test hors réseau vérifie l'API, le schéma et le commit dans le conteneur. Puis le workflow publie sha-<SHA complet> et met à jour dev uniquement si la branche pointe encore sur ce commit. Les exécutions sont sérialisées. Une relance réutilise et teste une image SHA existante sans la réécrire. Cette protection vaut pour ce workflow. Limiter les autres écrivains du package et conserver le digest pour une référence immuable au niveau du registre.

Contrôler la dernière exécution dans Actions → Kapowarr TPB dev, puis System → Status dans l'application (version et commit, également dans GET /api/system/about authentifié). Un push ne redémarre aucun service par défaut. Sans webhook, le prochain redéploiement Coolify récupère dev automatiquement grâce à pull_policy. Aucune modification de Compose entre deux mises à jour normales.

## Webhook facultatif

Dans les paramètres Actions du dépôt, définir les secrets TPB_COOLIFY_WEBHOOK (URL HTTPS de déploiement GET de la ressource de **test** fournie par Coolify) et TPB_COOLIFY_TOKEN (jeton Bearer limité au déploiement). Activer ensuite la variable de dépôt TPB_COOLIFY_ENABLED avec la valeur true. Sans cette variable le webhook reste désactivé. Il ne s'exécute qu'après promotion réussie de dev. Un échec du webhook ne retire pas l'image déjà publiée. Vérifier les journaux Coolify et le commit du service après redémarrage. Ne jamais y inscrire une cible de production ou committer les valeurs des secrets.

## Retour arrière

1. Désactiver le webhook, arrêter l'instance et sauvegarder hors des volumes de test la base, les fichiers WAL éventuels, les données et la configuration. Avant chaque migration, conserver une sauvegarde restaurable de la version précédente.
2. Dans la ressource de test, épingler exceptionnellement l'image à ghcr.io/charlesd61994/kapowarr-tpb:sha-<SHA complet validé> ou à ghcr.io/charlesd61994/kapowarr-tpb@sha256:<digest>. Vérifier la compatibilité du schéma et restaurer la sauvegarde correspondante si nécessaire. Ne jamais ouvrir simultanément la même base avec deux versions.
3. Redéployer, contrôler System → Status, les associations et la vue TPBs. Après correction validée, remettre dev et, si souhaité, réactiver le webhook.

## Stockage des étapes 4 et 5

Le Compose ci-dessus conserve les recueils et les issues reconstruites sous /app/db/tpb dans le volume de test persistant. Ne pas ajouter ce dossier comme racine de bibliothèque. Prévoir un système de fichiers qui accepte les liens physiques et de la place pour les originaux, le TPB, les restitutions et la sortie temporaire en cours. Sauvegarder ensemble, service arrêté, le répertoire tpb et la base. Une sauvegarde SQLite seule ne contient pas les CBZ. Ne jamais partager cette base entre deux instances actives.
