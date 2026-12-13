# Qualité de l'eau du robinet en France

Application web qui permet de consulter les résultats du **contrôle sanitaire de l'eau
distribuée**, commune par commune ou réseau par réseau, à partir des données ouvertes
publiées sur [data.gouv.fr](https://www.data.gouv.fr/fr/datasets/resultats-du-controle-sanitaire-de-leau-distribuee-commune-par-commune/)
par le ministère chargé de la santé (base SISE-Eaux, prélèvements réalisés par les ARS).

- **Site public** : recherche par commune, par réseau ou par paramètre, détail de chaque
  prélèvement avec les dépassements surlignés, graphiques d'évolution avec seuils et export
  CSV, carte des départements, page d'indicateurs de non-conformité.
- **Back office** : tableau de bord, téléchargement et mise à jour des données depuis
  data.gouv.fr avec diagnostic des fichiers, import, consultation des tables et purge.

Django 5.2 · DuckDB · Bootstrap 4 / AdminLTE 3 · Python 3.12 · version 1.2.0 ([notes de version](CHANGELOG.md))

![Page d'accueil](docs/screenshots/01-accueil.png)

---

## Sommaire

- [Fonctionnalités](#fonctionnalités)
  - [Site public](#site-public)
  - [Back office](#back-office)
- [Installation](#installation)
- [Charger les données](#charger-les-données)
- [Configuration](#configuration)
- [Tests](#tests)
- [Architecture](#architecture)
- [Sécurité](#sécurité)
- [Données et licence](#données-et-licence)

---

## Fonctionnalités

### Site public

#### Recherche par commune

Saisie du nom ou du code Insee, avec suggestions dès 2 lettres. Des exemples cliquables et
un texte d'aide guident la saisie. Les **5 dernières recherches** restent disponibles :
elles sont conservées dans le navigateur, jamais sur le serveur.

![Recherche par commune avec autocomplétion](docs/screenshots/02-recherche-commune-autocompletion.png)

Pour une commune, l'application affiche :

- le nombre d'années et de prélèvements ;
- les prélèvements **conformes / non conformes aux limites de qualité** (seuils sanitaires),
  calculés à partir des codes officiels de conformité bactériologique et physico-chimique ;
- les non-conformités aux *références* de qualité (indicateurs de fonctionnement, sans risque
  sanitaire direct) et les dérogations ;
- la liste des prélèvements les plus récents.

Quand plusieurs communes portent le même nom (≈ 1 500 cas en France), l'utilisateur choisit
la sienne au lieu de voir des résultats mélangés. Une barre de filtres (année, réseau,
conformité, ordre) affine ensuite la liste :

![Résultats pour une commune](docs/screenshots/03-resultats-commune.png)


![Choix entre communes homonymes](docs/screenshots/04-communes-homonymes.png)

#### Détail d'un prélèvement

Tous les paramètres analysés, avec résultat, unité, limites et références de qualité, et
lieu d'analyse (terrain ou laboratoire). Les paramètres qui dépassent une limite ou une
référence de qualité sont surlignés et placés en tête. Une icône ouvre le graphique
d'évolution de tout paramètre quantitatif mesuré au moins deux fois dans la commune.

![Détail d'un prélèvement](docs/screenshots/05-detail-prelevement.png)

#### Évolution d'un paramètre

Courbe chronologique interactive, puis distribution annuelle sous forme de boîtes à
moustaches : **commune / département / France entière**. Les valeurs aberrantes sont
comptées à part pour ne pas écraser l'échelle. Les **seuils** (limite de qualité en rouge,
référence de qualité en jaune, bornes basse et haute le cas échéant) sont tracés sur les
deux graphiques, et les mesures en dépassement sont marquées. Les mesures et la distribution
s'**exportent en CSV** (séparateur « ; », virgule décimale, lisible directement par Excel
ou LibreOffice).

Un encadré « En bref » explique en deux phrases ce qu'est le paramètre et pourquoi on le
surveille pour la santé (fiches dans `apps/waterdata/fiches_parametres.py` : ~110 paramètres
détaillés, explication par famille pour les autres pesticides, PFAS, HAP et solvants).

![Évolution des nitrates avec la limite de qualité](docs/screenshots/06-graphique-parametre.png)

#### Recherche par réseau

Par code réseau (UDI), unité de gestion ou exploitant, sur une partie du nom
(3 caractères minimum).

![Recherche par réseau](docs/screenshots/07-recherche-reseau.png)

#### Recherche par paramètre

Nitrates, pesticides, plomb, PFAS… : saisie du nom, du sigle (NO3, PB) ou du code du
paramètre, avec suggestions dès 2 lettres. Accents et majuscules sont facultatifs ; si
plusieurs paramètres correspondent, l'utilisateur choisit le sien. La page affiche :

- les limite et référence de qualité du paramètre ;
- le nombre d'analyses et de communes contrôlées, la valeur médiane (minimum, maximum) ;
- les **dépassements** de la limite et de la référence, avec le nombre de communes
  concernées et les départements les plus touchés ;
- la liste des analyses, filtrable par année, département et dépassement, triable par date
  ou par valeur, les dépassements étant surlignés.
- une **carte par département** (bouton « Carte par département ») : part des analyses
  dépassant la limite ou la référence, valeur médiane ou nombre d'analyses, avec encarts
  pour Paris et l'outre-mer. Un clic sur un département filtre la liste ; les données sont
  aussi consultables en tableau.

![Recherche par paramètre : nitrates en 2025](docs/screenshots/13-recherche-parametre.png)

![Carte par département : part des analyses de nitrates dépassant la limite en 2025](docs/screenshots/14-carte-departements.png)

#### Indicateurs de non-conformité

La page **Indicateurs** répond à la question « où l'eau est-elle le plus souvent non
conforme ? », sur toutes les années ou une seule, pour toutes les non-conformités ou
seulement les bactériologiques ou physico-chimiques :

- taux de prélèvements non conformes, communes touchées (et celles touchées chaque année),
  part des prélèvements dépassant une référence de qualité ;
- évolution par année (bactériologie / physico-chimie) ;
- départements au taux le plus élevé et paramètres le plus souvent en cause ;
- communes les plus souvent touchées, avec la récurrence par année ;
- réseaux et distributeurs les plus concernés.

Les classements ne retiennent que les entités ayant assez de prélèvements pour qu'un taux
ait du sens ; chaque ligne renvoie vers la recherche correspondante, déjà filtrée.

![Indicateurs de non-conformité](docs/screenshots/15-indicateurs.png)

### Back office

Réservé aux comptes « staff », avec une connexion limitée contre les tentatives répétées
de mots de passe.

![Connexion au back office](docs/screenshots/08-connexion-back-office.png)

#### Tableau de bord

Chiffres clés de la base (prélèvements, communes, réseaux, conformité, références
dépassées, départements, paramètres), détail par année et départements au taux de
non-conformité le plus élevé.

![Tableau de bord du back office](docs/screenshots/16-tableau-de-bord.png)

#### Mises à jour data.gouv.fr

L'écran compare, pour chaque année, la version publiée sur data.gouv.fr, les fichiers
présents sur le serveur et les données en base, puis **indique quoi faire** :

| Diagnostic | Action proposée |
|---|---|
| Fichier manquant, vide, tronqué ou aux colonnes inattendues | Retélécharger |
| Téléchargement interrompu, import incomplet en base | Retélécharger / réimporter |
| Nouvelle version publiée (corrections, année en cours) | Mettre à jour |
| Année publiée non téléchargée, ou téléchargée non importée | Télécharger / importer |
| Fichiers déposés à la main (version non vérifiable) | Remplacer par la version officielle |

Les traitements s'exécutent **en arrière-plan**, avec suivi de l'avancement et possibilité
d'annuler. Une fois le résultat lu, une case à cocher masque le message. Chaque archive est vérifiée (taille, empreinte SHA-1, contenu) avant de remplacer
les fichiers. Un import qui échoue laisse les données en base intactes.

![Mises à jour data.gouv.fr](docs/screenshots/09-mises-a-jour-datagouv.png)

#### Import, consultation et purge

- **Import** des fichiers déjà présents sur le serveur. La table communes / réseaux
  (UDI_COM) est **synchronisée automatiquement**, sans validation : l'année la plus récente
  fait référence, une année plus ancienne ajoute seulement les communes et réseaux absents
  (communes fusionnées depuis…), et rien n'est supprimé. Une page de contrôle permet de
  consulter les écarts.
- **Consultation** paginée des tables PLV, RESULT et UDI_COM, avec filtres par colonne et tri.
- **Purge** d'une année (PLV et RESULT).

| Import | Consultation | Purge |
|---|---|---|
| ![Import](docs/screenshots/10-import-donnees.png) | ![Consultation](docs/screenshots/11-consultation-table.png) | ![Purge](docs/screenshots/12-purge.png) |

---

## Installation

Prérequis : Python 3.12, environ **3 Go d'espace disque par année** de données
(≈ 2,3 Go de fichiers sources + ≈ 350 Mo en base).

```bash
git clone <url-du-dépôt> qualite-eau
cd qualite-eau
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt

# Configuration locale
cp .env.example .env
./.venv/bin/python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
# → coller la clé obtenue dans DJANGO_SECRET_KEY du fichier .env

./.venv/bin/python manage.py migrate
./.venv/bin/python manage.py createsuperuser
./.venv/bin/python manage.py runserver
```

- Site public : <http://127.0.0.1:8000/>
- Back office : <http://127.0.0.1:8000/backoffice/>

## Charger les données

Le plus simple est d'utiliser l'écran **Back office → Mises à jour data.gouv**. La même
chose est possible en ligne de commande :

```bash
# Diagnostic : années publiées et état local
./.venv/bin/python manage.py import_datagouv --liste

# Télécharger et importer une ou plusieurs années
./.venv/bin/python manage.py import_datagouv 2025 2026

# Appliquer toutes les recommandations du diagnostic (idéal en tâche planifiée)
./.venv/bin/python manage.py import_datagouv --auto
```

Autres options : `--depuis AAAA`, `--forcer`, `--sans-import`, `--import-seul`, `--garder-zip`
(voir `--help`).

Exemple de tâche cron mensuelle :

```cron
0 4 2 * *  cd /chemin/qualite-eau && ./.venv/bin/python manage.py import_datagouv --auto
```

## Configuration

La configuration se fait par variables d'environnement, ou par un fichier `.env` à la racine,
non versionné (voir [`.env.example`](.env.example)).

| Variable | Rôle | Défaut |
|---|---|---|
| `DJANGO_DEBUG` | Mode développement (`1`). **Ne jamais activer en production.** | désactivé |
| `DJANGO_SECRET_KEY` | Clé secrète Django, **obligatoire** hors mode debug | — |
| `DJANGO_ALLOWED_HOSTS` | Noms de domaine autorisés, séparés par des virgules | `localhost,127.0.0.1` en debug |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Origines de confiance, ex. `https://eau.example.fr` | — |
| `DJANGO_BEHIND_PROXY` | `1` si un proxy (nginx…) termine le HTTPS | `0` |
| `DJANGO_SECURE_SSL_REDIRECT` | Redirection HTTP → HTTPS | `1` hors debug |
| `DJANGO_HSTS_SECONDS` | Durée HSTS | 1 an hors debug |

Hors mode debug, les cookies sécurisés, la redirection HTTPS et HSTS sont activés.

## Tests

```bash
DJANGO_DEBUG=1 ./.venv/bin/python manage.py test apps.waterdata
```

Les tests utilisent une base et des fichiers temporaires, et simulent l'API data.gouv.fr :
ils ne touchent ni aux données locales ni au réseau.

## Architecture

```
config/                  Réglages Django, URLs
apps/
  frontoffice/           Site public (recherches, détail, graphiques)
  backoffice/            Back office (import, mises à jour data.gouv, consultation, purge)
    management/commands/import_datagouv.py
  waterdata/             Accès aux données (sans modèles Django)
    schema.py            Tables DuckDB (UDI_COM, PLV, RESULT)
    query.py             Requêtes du site public et du back office, cache
    ingestion.py         Import transactionnel des fichiers annuels, différences UDI_COM
    datagouv.py          API data.gouv.fr, téléchargement vérifié, diagnostic par année
    jobs.py              Traitements en arrière-plan (verrou, suivi, annulation)
    tests/
DATA/
  FICHIERS/AAAA/         Fichiers sources DIS_COM_UDI / DIS_PLV / DIS_RESULT (non versionnés)
  DUCKDB/qualite_eau.db  Base analytique (non versionnée)
  SPECS/                 Documentation officielle du jeu de données
```

- **DuckDB** stocke les données (≈ 50 millions de résultats pour 4 ans), car ses requêtes
  analytiques sont rapides. SQLite ne sert qu'aux comptes et sessions Django.
- Les tables suivent la documentation officielle : `UDI_COM.cdreseau → PLV.cdreseau`,
  `PLV.referenceprel → RESULT.referenceprel`.
- DuckDB n'accepte qu'un seul processus en écriture. Pendant un import, le site public
  affiche une page « mise à jour en cours » (HTTP 503) au lieu d'une erreur.

## Sécurité

- Requêtes SQL paramétrées, et noms de colonnes ou de tri limités à une liste autorisée.
- Échappement systématique des templates. Le JavaScript n'insère que du texte (`textContent`, `json_script`).
- Protection CSRF, actions sensibles en POST uniquement.
- Back office réservé aux comptes staff, et journal des imports et purges.
- Blocage temporaire après 5 échecs de connexion, y compris pour `/admin/`.
- Téléchargements limités aux domaines data.gouv.fr en HTTPS, avec vérification de
  l'empreinte, protection contre les archives piégées (noms de fichiers, taille
  décompressée) et remplacement atomique des fichiers.
- Recherches publiques avec longueur minimale et cache des statistiques lourdes.

## Données et licence

Code : [licence MIT](LICENSE).

Données : [Résultats du contrôle sanitaire de l'eau distribuée commune par commune](https://www.data.gouv.fr/fr/datasets/resultats-du-controle-sanitaire-de-leau-distribuee-commune-par-commune/),
ministère chargé de la santé, publiées sous
[Licence Ouverte / Open Licence 2.0](https://www.etalab.gouv.fr/licence-ouverte-open-licence/).

Le fond de carte des départements (`static/frontoffice/departements.json`) est tiré des
[contours administratifs Etalab](https://etalab-datasets.geo.data.gouv.fr/contours-administratifs/)
(version simplifiée à 1 000 m, Licence Ouverte 2.0). Pour le régénérer :
`python scripts/build_carte_departements.py departements-1000m.geojson`.

Polices : [IBM Plex Sans et IBM Plex Mono](https://github.com/IBM/plex), hébergées dans
`static/frontoffice/fonts/` sous [SIL Open Font License 1.1](static/frontoffice/fonts/OFL.txt).

Cette application n'est pas un service officiel : en cas de doute sur la qualité de l'eau,
référez-vous aux informations de votre mairie, de votre ARS ou de votre distributeur.
