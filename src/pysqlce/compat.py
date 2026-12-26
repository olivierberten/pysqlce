"""Drop-in replacement for the Python API of the ``sqlce`` package.

Code written for `boykopovar/sqlce <https://github.com/boykopovar/sqlce>`_
(0.3.x) runs unchanged on pysqlce by changing only the import::

    import pysqlce.compat as sqlce

    db = sqlce.SqlceDatabase("Northwind.sdf")          # or (path, password)
    for name in db.list_tables():
        print(name, db.row_count(name), [c.name for c in db.table_schema(name)])
    for row in db.iterate_table("Categories"):
        picture = row["Picture"].read()                 # ntext/image -> LazyLob

Code that should run with either library can pick whichever is installed::

    try:
        import sqlce
    except ImportError:
        import pysqlce.compat as sqlce

Same class, method and attribute names, same value types (``money`` as
``float``, ``ntext``/``image`` as :class:`LazyLob`), same exceptions
(``IndexError`` for an unknown table, ``RuntimeError`` for an unreadable
path, ``InvalidPasswordError``/``InvalidSdfError``/
``UnsupportedEncryptionModeError`` deriving from ``ValueError``).

Table and column names are matched as SQL Server Compact and sqlce 0.3.3
match them: without regard to case, and for column names also without
regard to width (full-width letters match ASCII ones). Rows are dicts whose
lookups follow that rule while their keys keep the stored spelling.

Differences with older sqlce versions: before 0.3.3, sqlce was
case-sensitive and misread rows written before ``ALTER TABLE ADD``; before
0.3.2, it lost tables in files over ~10 MB and truncated rows continued on
pages flagged 0x41. This module reads those files in full whatever sqlce
version the code was written for. ``SqlceDatabase`` also accepts
``os.PathLike`` paths.
"""

from __future__ import annotations

import datetime
import decimal
import enum
import os
import uuid
from typing import Dict, Iterator, List, Optional, Union

from . import database as _database
from . import types as _types
from ._rows import Lob as _Lob
from .errors import InvalidPasswordError, InvalidSdfError, UnsupportedEncryptionModeError

__all__ = [
    "ColumnSchema",
    "ColumnValue",
    "EncryptionMode",
    "FormatVersion",
    "InvalidPasswordError",
    "InvalidSdfError",
    "LazyLob",
    "LazyLobChunkIterator",
    "Row",
    "SqlceDatabase",
    "TableRowIterator",
    "UnsupportedEncryptionModeError",
]


class _NativeStyleEnum(enum.Enum):
    """Behaves like the pybind11 enums of ``sqlce``: ``.name``, ``.value``, ``int()``."""

    def __int__(self) -> int:
        return self.value

    def __index__(self) -> int:
        return self.value


class EncryptionMode(_NativeStyleEnum):
    NONE = 0
    TRIPLE_DES_SHA1 = 1
    AES128_SHA1 = 2
    AES128_SHA256 = 3
    AES256_SHA512 = 4


class FormatVersion(_NativeStyleEnum):
    UNKNOWN = 0
    SQLCE_30 = 3004180
    SQLCE_35 = 3505053
    SQLCE_35_SP2 = 3505625
    SQLCE_40 = 4000000


class LazyLobChunkIterator:
    """Iterator over the raw chunks of a :class:`LazyLob`; ``len()`` is the chunk count."""

    __slots__ = ("_chunks", "_count")

    def __init__(self, lob: _Lob):
        self._chunks = lob.chunks()
        self._count = lob.chunk_count

    def __iter__(self) -> "LazyLobChunkIterator":
        return self

    def __next__(self) -> bytes:
        return bytes(next(self._chunks))

    def __len__(self) -> int:
        return self._count


class LazyLob:
    """Lazy reference to an ``ntext`` or ``image`` value."""

    __slots__ = ("_lob",)

    def __init__(self, lob: _Lob):
        self._lob = lob

    def read(self) -> Union[str, bytes]:
        """The whole value: ``str`` for ntext, ``bytes`` for image."""
        return self._lob.read()

    def read_chunks(self) -> LazyLobChunkIterator:
        """The raw bytes, one chunk per page (one chunk, or none, for a value stored inline)."""
        return LazyLobChunkIterator(self._lob)

    def __repr__(self) -> str:
        return "<LazyLob %s length=%d>" % ("text" if self._lob.is_text else "binary", self._lob.length)


ColumnValue = Union[None, int, float, bool, str, bytes, datetime.datetime, decimal.Decimal, uuid.UUID, LazyLob]
Row = Dict[str, ColumnValue]


class ColumnSchema:
    """Description of one column, as returned by :meth:`SqlceDatabase.table_schema`."""

    __slots__ = ("_ordinal", "_name", "_type_name", "_declared_size", "_precision", "_scale")

    def __init__(self, column: _types.Column):
        self._ordinal = column.ordinal
        self._name = column.name
        self._type_name = column.type_name
        self._declared_size = column.size
        self._precision = column.precision
        self._scale = column.scale

    ordinal = property(lambda self: self._ordinal, doc="1-based position of the column.")
    name = property(lambda self: self._name)
    type_name = property(lambda self: self._type_name, doc="SQL type name, e.g. 'nvarchar'.")
    declared_size = property(lambda self: self._declared_size,
                             doc="Characters for nchar/nvarchar, bytes for binary/varbinary, else None.")
    precision = property(lambda self: self._precision)
    scale = property(lambda self: self._scale)

    def __repr__(self) -> str:
        return "ColumnSchema(ordinal=%d, name=%r, type_name=%r, declared_size=%r, precision=%r, scale=%r)" % (
            self._ordinal, self._name, self._type_name, self._declared_size, self._precision, self._scale)


class TableRowIterator:
    """Lazy row-by-row iterator returned by :meth:`SqlceDatabase.iterate_table`."""

    __slots__ = ("_rows", "_database")

    def __init__(self, database: "SqlceDatabase", table_name: str):
        self._database = database  # keeps the database alive, as in sqlce
        self._rows = database._rows(table_name)

    def __iter__(self) -> "TableRowIterator":
        return self

    def __next__(self) -> Row:
        return next(self._rows)


def _open_error(path) -> RuntimeError:
    return RuntimeError("cannot open file: %s" % os.fspath(path))


class SqlceDatabase:
    """A read-only SQL Server Compact database, with the API of ``sqlce.SqlceDatabase``."""

    def __init__(self, path: str, password: Optional[str] = None):
        try:
            self._db = _database.SqlceDatabase(os.fspath(path), password or None)
        except OSError:
            raise _open_error(path) from None

    # -- tables --------------------------------------------------------------------------
    def _require(self, table_name: str) -> str:
        try:
            return self._db.table_name(table_name)
        except KeyError:
            raise IndexError("no such table: %s" % table_name) from None

    def list_tables(self) -> List[str]:
        return self._db.tables()

    def table_schema(self, table_name: str) -> List[ColumnSchema]:
        return [ColumnSchema(c) for c in self._db.schema(self._require(table_name))]

    def _rows(self, table_name: str) -> Iterator[Row]:
        name = self._require(table_name)
        money = {c.name for c in self._db.schema(name) if c.type_name == "money"}
        for row in self._db.rows(name, lazy_lobs=True):
            for key, value in row.items():
                if value is None:
                    continue
                if isinstance(value, _Lob):
                    row[key] = LazyLob(value)
                elif key in money:
                    row[key] = float(value)
            yield row

    def read_table(self, table_name: str) -> List[Row]:
        return list(self._rows(table_name))

    def iterate_table(self, table_name: str) -> TableRowIterator:
        self._require(table_name)  # unknown table fails here, not at the first next()
        return TableRowIterator(self, table_name)

    def row_count(self, table_name: str) -> int:
        return self._db.row_count(self._require(table_name))

    # -- file properties -------------------------------------------------------------------
    def get_encryption_mode(self) -> EncryptionMode:
        return EncryptionMode(int(self._db.encryption_mode))

    def resolved_encryption_mode(self) -> EncryptionMode:
        return EncryptionMode(int(self._db.resolved_encryption_mode))

    def get_format_version(self) -> FormatVersion:
        return FormatVersion(int(self._db.format_version))

    def export_decrypted(self) -> bytes:
        return self._db.export_decrypted()

    @staticmethod
    def get_encryption_mode_from_file(path: str) -> EncryptionMode:
        try:
            return EncryptionMode(int(_database.SqlceDatabase.read_encryption_mode(os.fspath(path))))
        except OSError:
            raise _open_error(path) from None

    @staticmethod
    def get_format_version_from_file(path: str) -> FormatVersion:
        try:
            return FormatVersion(int(_database.SqlceDatabase.read_format_version(os.fspath(path))))
        except OSError:
            raise _open_error(path) from None

    @staticmethod
    def verify_password(path: str, password: str) -> bool:
        try:
            return _database.SqlceDatabase.verify_password(os.fspath(path), password)
        except OSError:
            raise _open_error(path) from None

    @staticmethod
    def verify_password_with_mode(path: str, password: str, mode: EncryptionMode) -> bool:
        if int(mode) == 0:
            raise UnsupportedEncryptionModeError(0)
        try:
            return _database.SqlceDatabase.verify_password(os.fspath(path), password, _types.EncryptionMode(int(mode)))
        except OSError:
            raise _open_error(path) from None
