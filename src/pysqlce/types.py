"""Public enums and small value types."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Optional, Tuple


def fold_name(name: str) -> str:
    """Normalise an identifier for comparison.

    SQL Server Compact compares table, column, index and constraint names
    without regard to case (``Personen`` and ``personen`` are the same table),
    so pysqlce does too.
    """
    return name.casefold()


_FULLWIDTH_TO_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}


def fold_column_name(name: str) -> str:
    """Like :func:`fold_name`, but also ignoring width, as SQL Server Compact does for column names.

    Full-width forms (``Ａ``, U+FF21) match their ASCII letters (``A``) in
    column names only; table names keep their width. This follows the
    engine's behaviour as measured by the sqlce test suite.
    """
    return name.translate(_FULLWIDTH_TO_ASCII).casefold()


class Row(dict):
    """A row as ``{column: value}``: a plain ``dict`` whose lookups ignore case.

    Keys keep the spelling stored in the database. ``row["PR_NAME"]``,
    ``row.get("pr_name")`` and ``"Pr_Name" in row`` all find the column
    ``pr_name``; exact spellings are found at normal ``dict`` speed.
    """

    __slots__ = ()

    def _resolve(self, key):
        if isinstance(key, str):
            folded = fold_column_name(key)
            for existing in dict.keys(self):
                if isinstance(existing, str) and fold_column_name(existing) == folded:
                    return existing
        raise KeyError(key)

    def __missing__(self, key):
        return dict.__getitem__(self, self._resolve(key))

    def __contains__(self, key) -> bool:
        if dict.__contains__(self, key):
            return True
        try:
            self._resolve(key)
        except KeyError:
            return False
        return True

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __repr__(self) -> str:
        return "Row(%s)" % dict.__repr__(self)


class FormatVersion(enum.IntEnum):
    UNKNOWN = 0
    SQLCE_30 = 3004180
    SQLCE_35 = 3505053
    SQLCE_35_SP2 = 3505625
    SQLCE_40 = 4000000


class EncryptionMode(enum.IntEnum):
    NONE = 0
    TRIPLE_DES_SHA1 = 1
    AES128_SHA1 = 2
    AES128_SHA256 = 3
    AES256_SHA512 = 4


class ColumnType(enum.IntEnum):
    """Internal SQL CE column type codes (``SysColumnType`` in the catalog)."""

    TINYINT = 0
    SMALLINT = 1
    INT = 3
    BIGINT = 5
    NCHAR = 7
    NVARCHAR = 8
    NTEXT = 9
    BINARY = 10
    VARBINARY = 11
    IMAGE = 12
    DATETIME = 13
    UNIQUEIDENTIFIER = 14
    BIT = 15
    REAL = 16
    FLOAT = 17
    MONEY = 18
    NUMERIC = 19
    ROWVERSION = 20
    UNKNOWN = 0xFFFF

    @property
    def sql_name(self) -> str:
        return "unknown" if self is ColumnType.UNKNOWN else self.name.lower()


@dataclass(frozen=True)
class Column:
    """Description of one column, as returned by :meth:`SqlceDatabase.schema`.

    ``size`` is the declared length in characters for ``nchar``/``nvarchar``
    and in bytes for ``binary``/``varbinary``; ``None`` for other types.
    """

    ordinal: int
    name: str
    type_name: str
    size: Optional[int] = None
    precision: Optional[int] = None
    scale: Optional[int] = None
    nullable: Optional[bool] = None
    identity: bool = False
    default: Optional[str] = None

    @property
    def sql_type(self) -> str:
        """Type as it would appear in a CREATE TABLE statement."""
        t = self.type_name
        if t in ("nchar", "nvarchar", "binary", "varbinary") and self.size is not None:
            return "%s(%d)" % (t, self.size)
        if t == "numeric" and self.precision is not None:
            return "numeric(%d,%d)" % (self.precision, self.scale or 0)
        return t


@dataclass(frozen=True)
class Index:
    name: str
    columns: Tuple[str, ...]
    unique: bool
    primary_key: bool = False


@dataclass(frozen=True)
class ForeignKey:
    name: str
    columns: Tuple[str, ...]
    ref_table: str
    ref_columns: Tuple[str, ...]
    on_delete: str = "NO ACTION"
    on_update: str = "NO ACTION"


@dataclass(frozen=True)
class TableInfo:
    """Full description of a table: columns, primary key, indexes, foreign keys.

    Nullability, identity, defaults, indexes and foreign keys are decoded on a
    best-effort basis from the system catalog.
    """

    name: str
    columns: Tuple[Column, ...]
    primary_key: Tuple[str, ...] = ()
    indexes: Tuple[Index, ...] = ()
    foreign_keys: Tuple[ForeignKey, ...] = ()
    row_count: Optional[int] = None

    def ddl(self) -> str:
        """A ``CREATE TABLE`` statement in SQL Server Compact syntax."""
        q = quote_identifier
        lines = []
        for c in self.columns:
            parts = ["    %s %s" % (q(c.name), c.sql_type)]
            if c.identity:
                parts.append("IDENTITY")
            if c.nullable is False:
                parts.append("NOT NULL")
            if c.default:
                parts.append("DEFAULT %s" % c.default)
            lines.append(" ".join(parts))
        if self.primary_key:
            pk = next((i.name for i in self.indexes if i.primary_key), None)
            prefix = "CONSTRAINT %s " % q(pk) if pk else ""
            lines.append("    %sPRIMARY KEY (%s)" % (prefix, ", ".join(q(n) for n in self.primary_key)))
        for fk in self.foreign_keys:
            line = "    CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)" % (
                q(fk.name), ", ".join(q(n) for n in fk.columns), q(fk.ref_table), ", ".join(q(n) for n in fk.ref_columns))
            if fk.on_delete != "NO ACTION":
                line += " ON DELETE " + fk.on_delete
            if fk.on_update != "NO ACTION":
                line += " ON UPDATE " + fk.on_update
            lines.append(line)
        statements = ["CREATE TABLE %s (\n%s\n);" % (q(self.name), ",\n".join(lines))]
        for index in self.indexes:
            if index.primary_key:
                continue
            statements.append("CREATE %sINDEX %s ON %s (%s);" % (
                "UNIQUE " if index.unique else "", q(index.name), q(self.name), ", ".join(q(n) for n in index.columns)))
        return "\n".join(statements)


def quote_identifier(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"
