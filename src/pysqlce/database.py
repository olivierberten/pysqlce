"""High-level read-only access to SQL Server Compact (.sdf) databases."""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import _format as F
from ._catalog import TableDef, build_tables
from ._pages import PageMap, root_row_count
from ._rows import RowDecoder, iter_records
from ._storage import (
    PageCipher,
    PageStorage,
    Source,
    compute_page_checksum,
    read_encryption_mode,
    read_first_page,
    read_format_version,
)
from .errors import InvalidPasswordError
from .types import Column, ColumnType, EncryptionMode, ForeignKey, FormatVersion, Index, Row, TableInfo, fold_name


class SqlceDatabase:
    """A read-only SQL Server Compact 3.x / 4.0 database.

    ``source`` is a path, a binary file object or the raw bytes of the file.
    ``password`` is required for encrypted databases.

    >>> with SqlceDatabase("Northwind.sdf") as db:
    ...     for row in db.rows("Customers"):
    ...         print(row["CompanyName"])
    """

    def __init__(self, source: Source, password: Optional[str] = None, *, cache_pages: int = 2048):
        page0 = read_first_page(source)
        self.format_version: FormatVersion = read_format_version(page0)
        self.encryption_mode: EncryptionMode = read_encryption_mode(page0)
        cipher = None
        if password:
            cipher = PageCipher(page0, password)
        elif self.encryption_mode != EncryptionMode.NONE:
            raise InvalidPasswordError("file is password-protected, password required")
        self._storage = PageStorage(source, cipher, cache_pages=cache_pages)
        try:
            self.resolved_encryption_mode: EncryptionMode = cipher.mode if cipher else EncryptionMode.NONE
            self._page_map = PageMap(self._storage)
            self._tables: Dict[str, TableDef] = build_tables(self._storage, self._page_map)
        except Exception:
            self._storage.close()
            raise
        self._decoders: Dict[str, RowDecoder] = {}

    # -- context management ---------------------------------------------------------
    def close(self) -> None:
        self._storage.close()

    def __enter__(self) -> "SqlceDatabase":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __repr__(self) -> str:
        return "<SqlceDatabase %r, %s, %d tables>" % (self._storage.name, self.format_version.name, len(self._tables))

    # -- metadata -----------------------------------------------------------------------
    @property
    def page_count(self) -> int:
        return self._storage.page_count

    def tables(self) -> List[str]:
        """Names of the user tables, as spelled in the database, sorted."""
        return sorted(t.name for t in self._tables.values())

    def _table(self, name: str) -> TableDef:
        table = self._tables.get(fold_name(name))
        if table is None:
            raise KeyError("no such table: %s" % name)
        return table

    def has_table(self, name: str) -> bool:
        """True if the table exists; like every name lookup in pysqlce, case-insensitive."""
        return fold_name(name) in self._tables

    def table_name(self, name: str) -> str:
        """The table name as spelled in this database (``"personen"`` -> ``"Personen"``)."""
        return self._table(name).name

    def columns(self, table: str) -> List[str]:
        return [c.name for c in self._table(table).columns]

    def schema(self, table: str) -> List[Column]:
        """Column descriptions of ``table`` in their declared order."""
        result = []
        for ordinal, c in enumerate(self._table(table).columns, start=1):
            t = c.type
            size = precision = scale = None
            if t in (ColumnType.NVARCHAR, ColumnType.NCHAR):
                size = c.size // 2
            elif t in (ColumnType.BINARY, ColumnType.VARBINARY):
                size = c.size
            elif t == ColumnType.IMAGE:
                size = 0x3FFFFFFF
            elif t == ColumnType.NTEXT:
                size = 0x1FFFFFFF
            fixed_precision = {
                ColumnType.BIT: (1, 0), ColumnType.TINYINT: (3, None), ColumnType.SMALLINT: (5, None),
                ColumnType.INT: (10, None), ColumnType.BIGINT: (19, None), ColumnType.REAL: (24, None),
                ColumnType.FLOAT: (53, None), ColumnType.MONEY: (19, 4), ColumnType.DATETIME: (23, 3),
            }
            if t in fixed_precision:
                precision, scale = fixed_precision[t]
            elif t == ColumnType.NUMERIC:
                precision, scale = c.precision, c.scale
            result.append(Column(ordinal, c.name, t.sql_name, size, precision, scale,
                                 c.nullable, c.identity, c.default))
        return result

    def table_info(self, table: str) -> TableInfo:
        """Columns plus primary key, indexes and foreign keys of ``table``."""
        t = self._table(table)
        return TableInfo(
            name=t.name,
            columns=tuple(self.schema(table)),
            primary_key=tuple(t.primary_key),
            indexes=tuple(Index(i.name, tuple(i.columns), i.unique, i.primary_key) for i in t.indexes),
            foreign_keys=tuple(
                ForeignKey(f.name, tuple(f.columns), f.ref_table, tuple(f.ref_columns), f.on_delete, f.on_update)
                for f in t.foreign_keys),
            row_count=self.row_count(table),
        )

    def ddl(self, table: Optional[str] = None) -> str:
        """``CREATE TABLE`` script for one table, or for all tables."""
        names = [self.table_name(table)] if table else self.tables()
        return "\n\n".join(self.table_info(n).ddl() for n in names)

    def row_count(self, table: str) -> int:
        """Number of rows, read from the table header (no scan) when available."""
        t = self._table(table)
        count = root_row_count(self._storage, self._page_map, t.root_logical_id)
        if count is not None:
            return count
        return sum(1 for _ in iter_records(self._storage, self._page_map, t))

    # -- data -----------------------------------------------------------------------------
    def _decoder(self, table: str, on_lob_error: str = "raise") -> RowDecoder:
        if on_lob_error not in ("raise", "null"):
            raise ValueError("on_lob_error must be 'raise' or 'null'")
        key = fold_name(table)
        decoder = self._decoders.get(key)
        if decoder is None:
            decoder = self._decoders[key] = RowDecoder(self._table(table), self._storage, self._page_map)
        decoder.on_lob_error = on_lob_error
        return decoder

    def read_stats(self, table: Optional[str] = None) -> Dict[str, int]:
        """Structural counters gathered while reading rows (multi-page rows, truncations)."""
        total: Dict[str, int] = {}
        for name, d in self._decoders.items():
            if table is None or name == fold_name(table):
                for k, v in d.stats.items():
                    total[k] = total.get(k, 0) + v
        return total

    @property
    def lob_errors(self) -> List[dict]:
        """Large values skipped with ``on_lob_error="null"`` (table, column, structure)."""
        return [e for d in self._decoders.values() for e in d.lob_errors]

    def iter_tuples(self, table: str, *, lazy_lobs: bool = False,
                    on_lob_error: str = "raise") -> Iterator[Tuple[Any, ...]]:
        """Iterate over the rows of ``table`` as tuples (in :meth:`columns` order)."""
        decoder = self._decoder(table, on_lob_error)
        for record in iter_records(self._storage, self._page_map, decoder.table, decoder.stats):
            yield tuple(decoder.decode(record, lazy_lobs))

    def rows(self, table: str, *, lazy_lobs: bool = False, on_lob_error: str = "raise") -> Iterator[Row]:
        """Iterate over the rows of ``table`` as ``{column: value}`` dicts.

        Rows are :class:`~pysqlce.Row` objects: plain dicts whose key lookups
        ignore case, like SQL Server Compact itself (``row["NAME"]`` finds
        the column ``Name``). Table names are case-insensitive as well.

        Value types: ``int``, ``float``, ``bool``, ``str``, ``bytes``,
        ``datetime.datetime``, ``decimal.Decimal`` (money, numeric),
        ``uuid.UUID`` or ``None``. ``ntext``/``image`` values are read
        eagerly unless ``lazy_lobs=True``, in which case they are
        :class:`~pysqlce.Lob` objects.

        ``on_lob_error="null"`` turns large values whose page chain cannot be
        resolved into ``None`` instead of raising; they are listed in
        :attr:`lob_errors` (structural details only).
        """
        decoder = self._decoder(table, on_lob_error)
        names = decoder.names
        for record in iter_records(self._storage, self._page_map, decoder.table, decoder.stats):
            yield Row(zip(names, decoder.decode(record, lazy_lobs)))

    def read_table(self, table: str) -> List[Row]:
        return list(self.rows(table))

    # -- encryption -------------------------------------------------------------------------
    def export_decrypted(self) -> bytes:
        """The whole file with every page decrypted and the encryption header cleared.

        The result is an unencrypted .sdf that SQL Server Compact can open
        without a password (useful before migrating with Microsoft tools).
        """
        pages = bytearray()
        for number in range(self._storage.page_count):
            pages += self._storage.page(number)
        if self.resolved_encryption_mode != EncryptionMode.NONE:
            for offset, length in (
                (F.PAGE0_MODE_OFFSET, 4),
                (F.PAGE0_VERIFIER_OFFSET, F.PAGE0_VERIFIER_LENGTH),
                (F.PAGE0_KEY_PARAM_OFFSET, F.PAGE0_KEY_PARAM_LENGTH),
                (F.PAGE0_PROVIDER_INFO_OFFSET, F.PAGE0_PROVIDER_INFO_LENGTH),
                (F.PAGE0_WAS_ENCRYPTED_FLAG_OFFSET, F.PAGE0_WAS_ENCRYPTED_FLAG_LENGTH),
            ):
                pages[offset:offset + length] = bytes(length)
            pages[0:4] = bytes(4)
            pages[0:4] = compute_page_checksum(bytes(pages[:F.PAGE_SIZE])).to_bytes(4, "little")
        return bytes(pages)

    @staticmethod
    def verify_password(source: Source, password: str, mode: Optional[EncryptionMode] = None) -> bool:
        cipher = PageCipher(read_first_page(source), password)
        return cipher.verify_with(mode) if mode is not None else cipher.verify()

    @staticmethod
    def read_encryption_mode(source: Source) -> EncryptionMode:
        return read_encryption_mode(read_first_page(source))

    @staticmethod
    def read_format_version(source: Source) -> FormatVersion:
        return read_format_version(read_first_page(source))


def open(source: Source, password: Optional[str] = None, **kwargs) -> SqlceDatabase:  # noqa: A001
    """Shorthand for :class:`SqlceDatabase`."""
    return SqlceDatabase(source, password, **kwargs)
