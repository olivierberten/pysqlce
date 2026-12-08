# pysqlce

*[Version française](README.fr.md)*

Read **Microsoft SQL Server Compact** databases (`.sdf`, versions 3.5 and 4.0) in **pure Python**, on Linux, macOS or Windows — no SQL CE runtime, no .NET, no ODBC, no required dependency.

```python
import pysqlce

with pysqlce.open("Northwind.sdf") as db:          # password="…" if encrypted
    print(db.tables())
    for row in db.rows("Customers"):
        print(row["CustomerID"], row["CompanyName"])
```

Or from the command line:

```bash
pysqlce sqlite database.sdf database.db     # full conversion to SQLite
```

## Installation

From the project directory (the one containing `pyproject.toml`):

```bash
pip install .                 # Python ≥ 3.8, no dependency
pip install ".[fast]"         # optional: `cryptography` makes decryption much faster
```

On distributions that protect the system Python (Debian, Ubuntu…), use a virtual environment:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[fast]"
```

or `pipx install ".[fast]"` to get only the `pysqlce` command.

## Features

- list tables, column schemas, row counts (read from the table header, no scan);
- stream rows as `dict` (`db.rows`) or tuples (`db.iter_tuples`);
- `ntext` / `image` values (multi-page LOBs) read directly, or lazily with `lazy_lobs=True` (`Lob` objects with `.read()` and `.chunks()`);
- rows split across several pages are reassembled;
- rows written before an `ALTER TABLE … ADD` (shorter records) are decoded correctly;
- names are case-insensitive, as in SQL Server Compact on Windows: `db.rows("personen")` reads the table `Personen`, and `row["pr_name"]` finds the column `PR_Name`;
- primary keys, `NOT NULL`, `IDENTITY`, default values, indexes and foreign keys (`db.table_info`, `db.ddl`);
- encrypted databases: 3DES/SHA-1, AES-128/SHA-1, AES-128/SHA-256, AES-256/SHA-512, algorithm detected automatically; AES and 3DES implemented in pure Python; `export_decrypted()` writes an unencrypted copy of the database;
- export to SQLite (with primary keys, foreign keys and indexes), CSV, JSON / JSON Lines;
- `pysqlce diagnose`: full structural check of a file, without showing any data.

### Python types

| SQL CE | Python |
|---|---|
| tinyint, smallint, int, bigint | `int` |
| bit | `bool` |
| real, float | `float` |
| money, numeric | `decimal.Decimal` (exact) |
| datetime | `datetime.datetime` (1/300 s precision, rounded to the millisecond) |
| nchar, nvarchar, ntext | `str` |
| binary, varbinary, image, rowversion | `bytes` |
| uniqueidentifier | `uuid.UUID` |
| NULL | `None` |

## API

```python
db = pysqlce.SqlceDatabase(source, password=None)   # path, binary file object or bytes
db.format_version          # FormatVersion.SQLCE_40 …
db.encryption_mode         # EncryptionMode.NONE / AES256_SHA512 …
db.tables()                # ['Categories', 'Customers', …] (spelling stored in the file)
db.has_table("customers")  # True: every name lookup ignores case
db.table_name("customers") # → "Customers"
db.columns("Orders")       # column names
db.schema("Orders")        # [Column(ordinal, name, type_name, size, precision, scale, nullable, identity, default)]
db.table_info("Orders")    # TableInfo: columns + primary_key + indexes + foreign_keys + row_count
db.ddl()                   # CREATE TABLE / CREATE INDEX script (SQL CE syntax)
db.row_count("Orders")
db.rows("Orders")          # iterator of Row (a dict whose key lookups ignore case)
db.iter_tuples("Orders")   # iterator of tuples
db.read_table("Orders")    # list of dicts
db.export_decrypted()      # bytes of a decrypted .sdf
SqlceDatabase.verify_password(path, "password")

from pysqlce.export import to_sqlite, to_csv, to_json
to_sqlite(db, "northwind.db")
```

Names: SQL Server Compact compares table, column, index and constraint names without regard to case, and so does pysqlce. Every method taking a table name accepts any spelling, references between tables in the catalog are resolved the same way, and rows are `pysqlce.Row` objects — plain `dict`s (equal to, and serialisable like, any dict) whose keys keep the stored spelling but whose lookups (`row[…]`, `row.get(…)`, `in`) ignore case. Code written against one file therefore works unchanged on another copy of the same application database whose tables are spelled `Personen` in one and `personen` in the other. Exports use the spelling stored in each file; SQLite table names are themselves case-insensitive.

Unreadable large values: by default an `ntext`/`image` value whose page chain cannot be resolved raises `InvalidSdfError`. With `on_lob_error="null"` (accepted by `rows`, `iter_tuples` and the export functions), such values become `None` and are listed in `db.lob_errors` (table, column and structural details only). `db.read_stats()` returns counters about multi-page rows and truncated records seen while reading.

## Command line

```bash
pysqlce info database.sdf                      # version, encryption, tables and row counts
pysqlce schema database.sdf [Table]            # CREATE TABLE …
pysqlce dump database.sdf Orders -f csv|json|jsonl [-o file] [-n 100]
pysqlce export database.sdf folder/ -f csv     # one file per table + schema.sql
pysqlce sqlite database.sdf database.db        # full conversion to SQLite
pysqlce diagnose database.sdf -o report.json   # full structural check (no data shown)
pysqlce decrypt database.sdf plain.sdf -p password
```

The password is given with `-p`, the `PYSQLCE_PASSWORD` environment variable, or asked interactively. `dump`, `export` and `sqlite` accept `--skip-bad-lobs` to write unreadable large values as NULL instead of stopping; a summary of what was skipped is printed at the end.

`diagnose` reads every row and prints, per table, the row count compared with the table header, the size distribution of large values, and how multi-page rows were followed. It only reports sizes, page numbers and page types, so its output can be shared safely when reporting a problem.

### Comparing with another export

`tools/compare_json.py` compares what pysqlce reads with an export made by other means, for instance with the real SQL CE engine on Windows (OLE DB / `adodbapi`), saved as JSON `{"Table": [[v1, v2, …], …]}`:

```bash
python3 tools/compare_json.py database.sdf export.json                # rows matched by primary key
python3 tools/compare_json.py database.sdf export.json --by-content   # rows matched by content
```

Table names are matched without regard to case. `--by-content` ignores keys and `*_id` columns, which is useful when the two files are different versions of a database whose ids were renumbered. Differences that only reflect representation (NULL vs empty string, trailing spaces, line endings, dates as text) are counted separately as tolerated. Values are never printed unless `--show` is given.

## Compatibility with `sqlce`

`pysqlce.compat` reproduces the Python API of the [`sqlce`](https://github.com/boykopovar/sqlce) package (0.3.x): same classes, methods and attributes (`list_tables`, `table_schema`, `read_table`, `iterate_table`, `ColumnSchema.declared_size`, `LazyLob.read_chunks`…), same value types (`money` as `float`, `ntext`/`image` as `LazyLob`) and same exceptions.

To migrate, existing code only needs a new import:

```python
import pysqlce.compat as sqlce
```

To write code that runs with either library, use whichever is installed:

```python
try:
    import sqlce                      # native (C++) package, if available
except ImportError:
    import pysqlce.compat as sqlce    # pure Python, works everywhere

db = sqlce.SqlceDatabase("Northwind.sdf")
for row in db.iterate_table("Categories"):
    picture = row["Picture"].read()
```

For such code to behave the same with both, spell table and column names exactly as `list_tables()` and `table_schema()` return them, since `sqlce` is case-sensitive, and compare enum members by `.name`. Note that `sqlce` cannot read some files completely (for instance rows written before `ALTER TABLE ADD`); swap the two imports to prefer pysqlce when that matters more than native speed.

The test suite runs both libraries side by side on the sample files and on encrypted copies in all four modes, and checks that tables, schemas, row counts, every value with its type, LOB chunking and `export_decrypted()` are identical. The only differences are improvements: names are case-insensitive, and databases that `sqlce` cannot read completely are read in full.

## Validation

- **Against the real SQL CE engine:** a real-world encrypted genealogy database (SQL CE 4.0, AES-128/SHA-256, 357 MB, 375,056 rows in 3 tables) was read with pysqlce on Linux and compared with an export of the same file made through the SQL CE engine on Windows (`adodbapi`). Every row of every table is identical.
- **Against the reference C++ implementation:** on Northwind, every table is identical value by value.
- **Public sample files** (Northwind 4.0, a 50 MB / 86-table Umbraco database, 3.5 databases): all rows are read and row counts match the table headers; the 1,027 XML documents stored as `ntext` in Umbraco parse. `python tests/fetch_samples.py` downloads them into `tests/data/` for the `pytest` suite.
- **Encryption:** besides the real AES-128/SHA-256 file above, copies of Northwind encrypted in all four modes give the same rows and the same `export_decrypted()` output as the reference implementation. Pure-Python AES and 3DES are checked against FIPS test vectors and against `cryptography`.

## Frequently asked questions

**Why is the SQLite file so much smaller than the `.sdf`?** Nothing is lost. SQL CE stores every `ntext`/`image` value longer than 248 bytes on at least one dedicated 4 KiB page that it never shares, so a database with many medium-sized notes is mostly empty space. Text is also stored as UTF-16 (2 bytes per character) while SQLite uses UTF-8. A 357 MB `.sdf` typically becomes a SQLite file of a few dozen MB. `pysqlce diagnose` shows how many large values each table holds.

## Known limitations

- **Read-only.**
- Versions 3.5 and 4.0 tested; 3.0 probably compatible but untested; the 2.0 format (old Windows Mobile) is not supported.
- Encryption is verified on a file encrypted by the real engine for AES-128/SHA-256 only; the other three modes are verified on copies encrypted with the same scheme. Non-ASCII passwords are encoded as UTF-16LE, the most likely behaviour of the engine, but this has not been checked on an engine-encrypted file.
- Large values over ~370 KB (two-level storage) follow the reference implementation's layout, but no sample file contained any; beyond ~6 MB, reading relies on an extrapolation.
- Nullability, IDENTITY, defaults, indexes and foreign keys are decoded from the system catalog (checked on Northwind and Umbraco). Index direction (ASC/DESC) is not decoded, and ON DELETE/UPDATE rules other than NO ACTION assume OLE DB numbering.
- Deleted ("ghost") rows are skipped: deleted data is not recovered.

## Authorship

pysqlce was written by **Claude**, Anthropic's AI model, at the request of **Olivier Berten**, who needed to recover a set of SQL CE databases on Linux. Claude ported the format description to Python, wrote the ciphers, the exports, the command line tool and the tests, and found and fixed the issues listed below. Olivier ran it on his own databases, which turned up the problems the public sample files did not show, and validated the result against exports made with the real SQL CE engine on Windows.

## Credits

The description of the file format comes from the reverse-engineering work published under the MIT licence by **boykopovar** ([sqlce](https://github.com/boykopovar/sqlce), C++). pysqlce is a pure-Python port of it, with three fixes that let it read more databases:

1. **Logical pages beyond ~2,500:** the reference shifts the numbering of every Map B page after the first one, so as soon as a database exceeds ~10 MB, pages are resolved to the wrong place and tables disappear (Umbraco sample: 0 tables found instead of 86).
2. **Tables altered with `ALTER TABLE ADD`:** each record starts with the number of columns it was written with; older, shorter rows were mis-decoded by the reference.
3. **Rows split across several pages:** the continuation of a row can sit on a data page whose type byte is `0x41` (type in the high nibble, flags in the low nibble). The reference ignored these continuations and truncated rows without any error (1,581 rows in the genealogy database above). pysqlce follows them, as well as any continuation whose target slot really is a continuation fragment, and counts them in `pysqlce diagnose`.

Licence: MIT.
