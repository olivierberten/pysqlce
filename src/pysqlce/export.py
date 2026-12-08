"""Export helpers: SQLite, CSV and JSON."""

from __future__ import annotations

import base64
import csv
import datetime as _dt
import json
import os
import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Iterable, Optional, TextIO

from .database import SqlceDatabase

_SQLITE_TYPES = {
    "tinyint": "INTEGER", "smallint": "INTEGER", "int": "INTEGER", "bigint": "INTEGER", "bit": "INTEGER",
    "real": "REAL", "float": "REAL", "money": "NUMERIC", "numeric": "NUMERIC",
    "nchar": "TEXT", "nvarchar": "TEXT", "ntext": "TEXT", "uniqueidentifier": "TEXT", "datetime": "DATETIME",
    "binary": "BLOB", "varbinary": "BLOB", "image": "BLOB", "rowversion": "BLOB",
}


def _sqlite_value(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, str, bytes)):
        return value
    if isinstance(value, Decimal):
        # Integral values stay exact as INTEGER; others become REAL under NUMERIC affinity.
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ", timespec="milliseconds")
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def to_sqlite(db: SqlceDatabase, path: str, tables: Optional[Iterable[str]] = None, *,
              constraints: bool = True, indexes: bool = True, overwrite: bool = False,
              progress=None, on_lob_error: str = "raise") -> None:
    """Copy tables (default: all) into a new SQLite database at ``path``.

    Column types are mapped to SQLite affinities, datetimes are stored as ISO
    text (``YYYY-MM-DD HH:MM:SS.mmm``), GUIDs as text, money/numeric as
    numbers. With ``constraints`` the primary keys, NOT NULL and foreign keys
    are recreated; with ``indexes`` the secondary indexes too.
    """
    if os.path.exists(path):
        if not overwrite:
            raise FileExistsError(path)
        os.remove(path)
    # Table names are case-insensitive; use the spelling stored in the database.
    names = [db.table_name(t) for t in tables] if tables is not None else db.tables()
    folded_names = {n.casefold() for n in names}
    con = sqlite3.connect(path)
    try:
        with con:
            for name in names:
                info = db.table_info(name)
                defs = []
                for c in info.columns:
                    col = "%s %s" % (_q(c.name), _SQLITE_TYPES.get(c.type_name, "BLOB"))
                    if constraints and c.nullable is False:
                        col += " NOT NULL"
                    defs.append(col)
                if constraints and info.primary_key:
                    defs.append("PRIMARY KEY (%s)" % ", ".join(_q(n) for n in info.primary_key))
                if constraints:
                    for fk in info.foreign_keys:
                        if fk.ref_columns and fk.ref_table.casefold() in folded_names:
                            defs.append("FOREIGN KEY (%s) REFERENCES %s (%s)" % (
                                ", ".join(_q(n) for n in fk.columns), _q(fk.ref_table),
                                ", ".join(_q(n) for n in fk.ref_columns)))
                con.execute("CREATE TABLE %s (\n  %s\n)" % (_q(name), ",\n  ".join(defs)))
                placeholders = ", ".join("?" * len(info.columns))
                sql = "INSERT INTO %s VALUES (%s)" % (_q(name), placeholders)
                batch = []
                count = 0
                for row in db.iter_tuples(name, on_lob_error=on_lob_error):
                    batch.append(tuple(_sqlite_value(v) for v in row))
                    if len(batch) >= 1000:
                        con.executemany(sql, batch)
                        count += len(batch)
                        batch.clear()
                if batch:
                    con.executemany(sql, batch)
                    count += len(batch)
                if indexes:
                    for index in info.indexes:
                        if index.primary_key or not index.columns:
                            continue
                        con.execute("CREATE %sINDEX %s ON %s (%s)" % (
                            "UNIQUE " if index.unique else "", _q("%s_%s" % (name, index.name)), _q(name),
                            ", ".join(_q(n) for n in index.columns)))
                if progress:
                    progress(name, count)
    finally:
        con.close()


def _text_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ", timespec="milliseconds")
    return value


def to_csv(db: SqlceDatabase, table: str, out: TextIO, *, header: bool = True, limit: Optional[int] = None,
           on_lob_error: str = "raise") -> int:
    """Write ``table`` as CSV (NULL -> empty, binary -> 0x… hex). Returns the row count."""
    writer = csv.writer(out)
    if header:
        writer.writerow(db.columns(table))
    n = 0
    for row in db.iter_tuples(table, on_lob_error=on_lob_error):
        if limit is not None and n >= limit:
            break
        writer.writerow([_text_value(v) for v in row])
        n += 1
    return n


def json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, _dt.datetime):
        return value.isoformat(timespec="milliseconds")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    raise TypeError("not JSON serializable: %r" % type(value))


def to_json(db: SqlceDatabase, table: str, out: TextIO, *, lines: bool = False, limit: Optional[int] = None,
            on_lob_error: str = "raise") -> int:
    """Write ``table`` as a JSON array (or JSON Lines). Binary values are base64."""
    n = 0
    if not lines:
        out.write("[")
    for row in db.rows(table, on_lob_error=on_lob_error):
        if limit is not None and n >= limit:
            break
        text = json.dumps(row, default=json_default, ensure_ascii=False)
        if lines:
            out.write(text + "\n")
        else:
            out.write(("," if n else "") + "\n  " + text)
        n += 1
    if not lines:
        out.write("\n]\n")
    return n
