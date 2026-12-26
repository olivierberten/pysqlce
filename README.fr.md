# pysqlce

*[English version](README.md)*

Lecture des bases **Microsoft SQL Server Compact** (`.sdf`, versions 3.5 et 4.0) en **Python pur**, sur Linux, macOS ou Windows — sans runtime SQL CE, sans .NET, sans ODBC, sans dépendance obligatoire.

```python
import pysqlce

with pysqlce.open("Northwind.sdf") as db:          # password="…" si la base est chiffrée
    print(db.tables())
    for row in db.rows("Customers"):
        print(row["CustomerID"], row["CompanyName"])
```

Ou en ligne de commande :

```bash
pysqlce sqlite base.sdf base.db            # conversion complète vers SQLite
```

## Installation

Depuis le dossier du projet (celui qui contient `pyproject.toml`) :

```bash
pip install .                 # Python ≥ 3.8, aucune dépendance
pip install ".[fast]"         # optionnel : `cryptography` accélère fortement le déchiffrement
```

Sur les distributions qui protègent le Python du système (Debian, Ubuntu…), utilisez un environnement virtuel :

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[fast]"
```

ou `pipx install ".[fast]"` pour n'avoir que la commande `pysqlce`.

## Fonctionnalités

- liste des tables, schéma des colonnes, nombre de lignes (lu dans l'en-tête de la table, sans parcours) ;
- lecture des lignes en flux, en `dict` (`db.rows`) ou en tuples (`db.iter_tuples`) ;
- valeurs `ntext` / `image` (LOB sur plusieurs pages) lues directement, ou paresseusement avec `lazy_lobs=True` (objets `Lob` avec `.read()` et `.chunks()`) ;
- reconstitution des lignes réparties sur plusieurs pages ;
- décodage correct des lignes écrites avant un `ALTER TABLE … ADD` (enregistrements plus courts) ;
- noms insensibles à la casse, comme dans SQL Server Compact sous Windows : `db.rows("personen")` lit la table `Personen`, et `row["pr_name"]` trouve la colonne `PR_Name` ;
- clés primaires, `NOT NULL`, `IDENTITY`, valeurs par défaut, index et clés étrangères (`db.table_info`, `db.ddl`) ;
- bases chiffrées : 3DES/SHA-1, AES-128/SHA-1, AES-128/SHA-256, AES-256/SHA-512, algorithme détecté automatiquement ; AES et 3DES implémentés en Python pur ; `export_decrypted()` produit une copie non chiffrée de la base ;
- export SQLite (avec clés primaires, clés étrangères et index), CSV, JSON / JSON Lines ;
- `pysqlce diagnose` : contrôle structurel complet d'un fichier, sans afficher aucune donnée.

### Types Python

| SQL CE | Python |
|---|---|
| tinyint, smallint, int, bigint | `int` |
| bit | `bool` |
| real, float | `float` |
| money, numeric | `decimal.Decimal` (exact) |
| datetime | `datetime.datetime` (précision 1/300 s, arrondie à la milliseconde) |
| nchar, nvarchar, ntext | `str` |
| binary, varbinary, image, rowversion | `bytes` |
| uniqueidentifier | `uuid.UUID` |
| NULL | `None` |

## API

```python
db = pysqlce.SqlceDatabase(source, password=None)   # chemin, objet fichier binaire ou bytes
db.format_version          # FormatVersion.SQLCE_40 …
db.encryption_mode         # EncryptionMode.NONE / AES256_SHA512 …
db.tables()                # ['Categories', 'Customers', …] (orthographe enregistrée dans le fichier)
db.has_table("customers")  # True : toutes les recherches de noms ignorent la casse
db.table_name("customers") # → "Customers"
db.columns("Orders")       # noms des colonnes
db.schema("Orders")        # [Column(ordinal, name, type_name, size, precision, scale, nullable, identity, default)]
db.table_info("Orders")    # TableInfo : colonnes + primary_key + indexes + foreign_keys + row_count
db.ddl()                   # script CREATE TABLE / CREATE INDEX (syntaxe SQL CE)
db.row_count("Orders")
db.rows("Orders")          # itérateur de Row (dict dont les clés ignorent la casse)
db.iter_tuples("Orders")   # itérateur de tuples
db.read_table("Orders")    # liste de dict
db.export_decrypted()      # bytes d'un .sdf déchiffré
SqlceDatabase.verify_password(chemin, "motdepasse")

from pysqlce.export import to_sqlite, to_csv, to_json
to_sqlite(db, "northwind.db")
```

Noms : SQL Server Compact compare les noms de tables, de colonnes, d'index et de contraintes sans tenir compte de la casse, et pysqlce fait de même. Toutes les méthodes qui prennent un nom de table acceptent n'importe quelle graphie, les références entre tables du catalogue sont résolues de la même façon, et les lignes sont des objets `pysqlce.Row` : de simples `dict` (égaux à un dict ordinaire et sérialisables comme lui) dont les clés gardent l'orthographe enregistrée, mais dont les recherches (`row[…]`, `row.get(…)`, `in`) ignorent la casse et, pour les colonnes, la largeur des caractères (`Ａ` pleine chasse correspond à `A`), comme le moteur. Un même code fonctionne donc tel quel sur deux copies de la base d'une même application dont les tables s'appellent `Personen` dans l'une et `personen` dans l'autre. Les exports reprennent l'orthographe enregistrée dans chaque fichier ; les noms de tables SQLite sont eux-mêmes insensibles à la casse.

Valeurs longues illisibles : par défaut, une valeur `ntext`/`image` dont la chaîne de pages ne peut pas être reconstituée lève `InvalidSdfError`. Avec `on_lob_error="null"` (accepté par `rows`, `iter_tuples` et les fonctions d'export), ces valeurs deviennent `None` et sont listées dans `db.lob_errors` (table, colonne et détails structurels uniquement). `db.read_stats()` renvoie des compteurs sur les lignes réparties sur plusieurs pages et les enregistrements tronqués rencontrés pendant la lecture.

## Ligne de commande

```bash
pysqlce info base.sdf                      # version, chiffrement, tables et nombres de lignes
pysqlce schema base.sdf [Table]            # CREATE TABLE …
pysqlce dump base.sdf Orders -f csv|json|jsonl [-o fichier] [-n 100]
pysqlce export base.sdf dossier/ -f csv    # un fichier par table + schema.sql
pysqlce sqlite base.sdf base.db            # conversion complète vers SQLite
pysqlce diagnose base.sdf -o rapport.json  # contrôle structurel complet (aucune donnée affichée)
pysqlce decrypt base.sdf clair.sdf -p motdepasse
```

Le mot de passe se passe avec `-p`, la variable d'environnement `PYSQLCE_PASSWORD`, ou est demandé de façon interactive. `dump`, `export` et `sqlite` acceptent `--skip-bad-lobs` pour écrire les valeurs longues illisibles à NULL au lieu de s'arrêter ; un résumé de ce qui a été ignoré s'affiche à la fin.

`diagnose` lit toutes les lignes et affiche, pour chaque table, le nombre de lignes comparé à l'en-tête de la table, la répartition des tailles des valeurs longues, et la façon dont les lignes réparties sur plusieurs pages ont été suivies. Il ne montre que des tailles, des numéros et des types de pages : sa sortie peut donc être partagée sans risque pour signaler un problème.

### Comparer avec un autre export

`tools/compare_json.py` compare ce que lit pysqlce avec un export obtenu autrement, par exemple avec le vrai moteur SQL CE sous Windows (OLE DB / `adodbapi`), enregistré en JSON `{"Table": [[v1, v2, …], …]}` :

```bash
python3 tools/compare_json.py base.sdf export.json                # lignes associées par clé primaire
python3 tools/compare_json.py base.sdf export.json --by-content   # lignes associées par contenu
```

Les noms de tables sont associés sans tenir compte de la casse. `--by-content` ignore les clés et les colonnes `*_id`, ce qui est utile quand les deux fichiers sont des versions différentes d'une base dont les identifiants ont été renumérotés. Les différences de pure représentation (NULL ou chaîne vide, espaces en fin de texte, fins de ligne, dates en texte) sont comptées à part comme tolérées. Les valeurs ne sont jamais affichées, sauf avec `--show`.

## Compatibilité avec `sqlce`

`pysqlce.compat` reproduit l'API Python du paquet [`sqlce`](https://github.com/boykopovar/sqlce) (0.3.x) : mêmes classes, méthodes et attributs (`list_tables`, `table_schema`, `read_table`, `iterate_table`, `ColumnSchema.declared_size`, `LazyLob.read_chunks`…), mêmes types de valeurs (`money` en `float`, `ntext`/`image` en `LazyLob`) et mêmes exceptions.

Pour migrer, un code existant n'a besoin que d'un nouvel import :

```python
import pysqlce.compat as sqlce
```

Pour écrire du code qui fonctionne avec l'une ou l'autre bibliothèque, utilisez celle qui est installée :

```python
try:
    import sqlce                      # paquet natif (C++), s'il est disponible
except ImportError:
    import pysqlce.compat as sqlce    # Python pur, fonctionne partout

db = sqlce.SqlceDatabase("Northwind.sdf")
for row in db.iterate_table("Categories"):
    picture = row["Picture"].read()
```

Avec sqlce 0.3.3 ou plus récent, les deux se comportent de la même façon, noms de tables et de colonnes insensibles à la casse compris : la suite de tests les fait tourner côte à côte sur tous les fichiers d'exemple (Umbraco compris) et sur des copies chiffrées dans les quatre modes, et vérifie que tables, schémas, nombres de lignes, chaque valeur avec son type, le découpage des LOB, la recherche des noms, la vérification des mots de passe et `export_decrypted()` sont identiques. Comparez les membres des enums par leur `.name`, car chaque bibliothèque a ses propres classes d'enum.

Les versions plus anciennes de sqlce diffèrent : avant la 0.3.3, elles sont sensibles à la casse et décodent mal les lignes écrites avant un `ALTER TABLE ADD` ; avant la 0.3.2, elles perdent des tables dans les fichiers de plus de ~10 Mo et tronquent les lignes dont la suite se trouve sur une page marquée `0x41`. `pysqlce.compat` lit ces fichiers en entier, quelle que soit la version pour laquelle le code a été écrit.

## Validation

- **Avec le vrai moteur SQL CE :** une base généalogique réelle et chiffrée (SQL CE 4.0, AES-128/SHA-256, 357 Mo, 375 056 lignes dans 3 tables) a été lue avec pysqlce sous Linux et comparée à un export du même fichier fait par le moteur SQL CE sous Windows (`adodbapi`). Toutes les lignes de toutes les tables sont identiques.
- **Avec l'implémentation C++ de référence :** avec sqlce 0.3.3, toutes les tables de tous les fichiers d'exemple et des copies chiffrées sont identiques, valeur par valeur (`tests/test_compat.py`, qui s'exécute quand `sqlce` est installé).
- **Fichiers d'exemple publics** (Northwind 4.0, une base Umbraco de 50 Mo / 86 tables, des bases 3.5) : toutes les lignes sont lues et les nombres de lignes concordent avec les en-têtes de table ; les 1 027 documents XML stockés en `ntext` dans Umbraco se parsent. `python tests/fetch_samples.py` les télécharge dans `tests/data/` pour la suite `pytest`.
- **Chiffrement :** outre le vrai fichier AES-128/SHA-256 ci-dessus, des copies de Northwind chiffrées dans les quatre modes donnent les mêmes lignes et le même résultat d'`export_decrypted()` que l'implémentation de référence. AES et 3DES en Python pur sont vérifiés contre les vecteurs de test FIPS et contre `cryptography`.

## Questions fréquentes

**Pourquoi le fichier SQLite est-il tellement plus petit que le `.sdf` ?** Rien ne se perd. SQL CE range chaque valeur `ntext`/`image` de plus de 248 octets dans au moins une page de 4 Ko qui lui est réservée et n'est jamais partagée : une base contenant beaucoup de notes de taille moyenne est donc surtout faite de place vide. Le texte y est en outre stocké en UTF-16 (2 octets par caractère), alors que SQLite utilise l'UTF-8. Un `.sdf` de 357 Mo devient ainsi un fichier SQLite de quelques dizaines de Mo. `pysqlce diagnose` indique combien de valeurs longues contient chaque table.

## Limites connues

- **Lecture seule.**
- Versions 3.5 et 4.0 testées ; 3.0 probablement compatible mais non testée ; le format 2.0 (ancien Windows Mobile) n'est pas pris en charge.
- Le chiffrement n'est vérifié sur un fichier chiffré par le vrai moteur que pour AES-128/SHA-256 ; les trois autres modes le sont sur des copies chiffrées selon le même schéma. Les mots de passe non-ASCII sont encodés en UTF-16LE, l'encodage que la suite de tests de sqlce vérifie sur des fichiers chiffrés par le moteur.
- Les valeurs longues de plus de ~370 Ko (stockage à deux niveaux) suivent la structure de l'implémentation de référence, mais aucun fichier d'exemple n'en contenait ; au-delà de ~6 Mo, la lecture repose sur une extrapolation.
- Nullabilité, IDENTITY, valeurs par défaut, index et clés étrangères sont décodés depuis le catalogue système (vérifiés sur Northwind et Umbraco). Le sens des index (ASC/DESC) n'est pas décodé, et les règles ON DELETE/UPDATE autres que NO ACTION supposent la numérotation OLE DB.
- Les lignes supprimées (« ghost ») sont ignorées : les données effacées ne sont pas récupérées.

## Auteurs

pysqlce a été écrit par **Claude**, le modèle d'IA d'Anthropic, à la demande d'**Olivier Berten**, qui avait besoin de récupérer un ensemble de bases SQL CE sous Linux. Claude a porté la description du format en Python et écrit les algorithmes de chiffrement, les exports, l'outil en ligne de commande et les tests ; il a aussi trouvé et corrigé dans pysqlce les problèmes décrits ci-dessous, et rédigé les rapports de bug pour sqlce. Olivier l'a fait tourner sur ses propres bases, ce qui a révélé les problèmes que les fichiers d'exemple publics ne montraient pas, a validé le résultat en le comparant à des exports faits avec le vrai moteur SQL CE sous Windows, et a déposé les rapports.

## Crédits

La description du format provient du travail de rétro-ingénierie publié sous licence MIT par **boykopovar** ([sqlce](https://github.com/boykopovar/sqlce), C++). pysqlce en est un portage en Python pur. L'écriture du portage et son utilisation sur des bases réelles ont fait apparaître cinq problèmes, signalés à sqlce et corrigés depuis :

1. **Pages logiques au-delà de ~2 500** (sqlce #2, corrigé dans la 0.3.2) : la numérotation de toutes les pages Map B après la première était décalée, si bien que dès qu'une base dépassait ~10 Mo, des pages étaient mal résolues et des tables disparaissaient (exemple Umbraco : 0 table trouvée au lieu de 86).
2. **Lignes réparties sur plusieurs pages** (sqlce #4, corrigé dans la 0.3.2) : la suite d'une ligne peut se trouver sur une page de données dont l'octet de type vaut `0x41` (le type dans le premier chiffre hexadécimal, des indicateurs dans le second). Ces suites étaient ignorées et les lignes tronquées sans aucune erreur (1 581 lignes dans la base généalogique ci-dessus). pysqlce suit aussi toute suite dont l'emplacement visé est bien un fragment de suite, et les compte dans `pysqlce diagnose`.
3. **Tables modifiées par `ALTER TABLE ADD`** (sqlce #3, corrigé dans la 0.3.3) : chaque enregistrement commence par le nombre de colonnes avec lequel il a été écrit ; les anciennes lignes, plus courtes, étaient mal décodées.
4. **Mots de passe non-ASCII** (sqlce #5, corrigé dans la 0.3.3) : ils doivent être encodés en UTF-16LE.
5. **Noms insensibles à la casse** (sqlce #8, corrigé dans la 0.3.3) : les noms de tables et de colonnes doivent être comparés comme le fait le moteur. La correction de sqlce, testée avec le moteur, a aussi montré que les noms de colonnes ignorent la largeur des caractères ; pysqlce s'y conforme.

Licence : MIT.
