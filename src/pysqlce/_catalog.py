"""System catalog: discovers tables and their columns."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import _format as F
from ._pages import PageMap, heap_pages, page_rows, page_type, owner_object_id
from ._storage import PageStorage
from .errors import InvalidSdfError
from .types import ColumnType, fold_name

_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_U64 = struct.Struct("<Q").unpack_from

# Field kinds of the catalog's own (fixed) schema
TINYINT, SMALLINT, INT, INT_ALT, BIGINT, VAR_WCHAR, VAR_BIN, VAR_BIN_ALT, BIT = (
    "tinyint", "smallint", "int", "int_alt", "bigint", "var_wchar", "var_bin", "var_bin_alt", "bit")

COMMON, TABLE, INDEX, COLUMN, CONSTRAINT = 255, 1, 2, 4, 8

# (name, kind, column id, object type it applies to)
CATALOG_SCHEMA: Tuple[Tuple[str, str, int, int], ...] = (
    ("SysObjectType", SMALLINT, 0, COMMON),
    ("SysObjectOwner", VAR_WCHAR, 1, COMMON),
    ("SysObjectName", VAR_WCHAR, 2, COMMON),
    ("SysObjectIsSystem", BIT, 3, COMMON),
    ("SysObjectVersion", BIGINT, 4, COMMON),
    ("SysObjectOrdinal", SMALLINT, 5, COMMON),
    ("SysObjectCedbInfo", INT_ALT, 6, COMMON),
    ("SysTablePageId", INT_ALT, 7, TABLE),
    ("SysTableNick", INT, 8, TABLE),
    ("SysTableTrackingType", SMALLINT, 9, TABLE),
    ("SysTableDdlGranted", INT_ALT, 10, TABLE),
    ("SysTableReadOnly", BIT, 11, TABLE),
    ("SysTableCompressed", BIT, 12, TABLE),
    ("SysColumnType", SMALLINT, 13, COLUMN),
    ("SysColumnSize", SMALLINT, 14, COLUMN),
    ("SysColumnPrecision", TINYINT, 15, COLUMN),
    ("SysColumnScale", TINYINT, 16, COLUMN),
    ("SysColumnFixed", BIT, 17, COLUMN),
    ("SysColumnNullable", BIT, 18, COLUMN),
    ("SysColumnWriteable", BIT, 19, COLUMN),
    ("SysColumnAutoType", SMALLINT, 20, COLUMN),
    ("SysColumnPosition", SMALLINT, 21, COLUMN),
    ("SysColumnDefault", VAR_WCHAR, 22, COLUMN),
    ("SysColumnCompressed", BIT, 23, COLUMN),
    ("SysIndexRoot", INT_ALT, 24, INDEX),
    ("SysIndexKey", VAR_BIN, 25, INDEX),
    ("SysIndexUnique", BIT, 26, INDEX),
    ("SysIndexNullOption", SMALLINT, 27, INDEX),
    ("SysIndexPositional", BIT, 28, INDEX),
    ("SysIndexHistogram", VAR_BIN_ALT, 29, INDEX),
    ("SysConstraintType", INT_ALT, 30, CONSTRAINT),
    ("SysConstraintIndex", VAR_WCHAR, 31, CONSTRAINT),
    ("SysConstraintTargetIndex", VAR_WCHAR, 32, CONSTRAINT),
    ("SysConstraintTargetTable", VAR_WCHAR, 33, CONSTRAINT),
    ("SysConstraintOnDelete", INT_ALT, 34, CONSTRAINT),
    ("SysConstraintOnUpdate", INT_ALT, 35, CONSTRAINT),
    ("SysConstraintKey", VAR_BIN, 36, CONSTRAINT),
    ("SysConstraintColumn", VAR_WCHAR, 37, CONSTRAINT),
)

_FIXED_SIZE = {TINYINT: 1, SMALLINT: 2, INT: 4, INT_ALT: 4, BIGINT: 8}
_VAR_KINDS = (VAR_WCHAR, VAR_BIN, VAR_BIN_ALT)
# The 16-bit "bit region" holds the catalog's bit fields in schema order
# (bit 0 = SysObjectIsSystem, bit 3 = SysColumnFixed, bit 4 = SysColumnNullable...).
_BIT_FIELDS = [f for f in CATALOG_SCHEMA if f[1] == BIT]
_PRESENCE_BYTES = (len(CATALOG_SCHEMA) + 7) // 8
_FIXED_FIELDS = [f for f in CATALOG_SCHEMA if f[1] in _FIXED_SIZE]
_VAR_FIELDS = [f for f in CATALOG_SCHEMA if f[1] in _VAR_KINDS]
_FIXED_REGION_END = (F.CATALOG_ROW_HEADER_LENGTH + _PRESENCE_BYTES + F.CATALOG_BIT_REGION_BYTES
                     + sum(_FIXED_SIZE[f[1]] for f in _FIXED_FIELDS))


def _is_null(presence: bytes, column_id: int) -> bool:
    byte_index = column_id >> 3
    if byte_index >= len(presence):
        return True
    return bool((presence[byte_index] >> (column_id & 7)) & 1)


def _decode_name(chunk: bytes, compressed: bool) -> str:
    """Decode an identifier stored in the catalog.

    Identifiers are normally stored in the "compressed" one-byte form; a
    non-compressed value is UTF-16LE.
    """
    if compressed:
        text = chunk.decode("latin-1")
    else:
        text = chunk[: len(chunk) // 2 * 2].decode("utf-16-le", errors="replace")
    nul = text.find("\x00")
    return text if nul < 0 else text[:nul]


@dataclass
class CatalogRow:
    object_type: int
    values: Dict[str, object] = field(default_factory=dict)

    def get(self, name: str, default=None):
        return self.values.get(name, default)


def decode_catalog_row(row: bytes) -> Optional[CatalogRow]:
    if len(row) < F.CATALOG_ROW_HEADER_LENGTH + _PRESENCE_BYTES:
        return None
    presence = row[F.CATALOG_ROW_HEADER_LENGTH:F.CATALOG_ROW_HEADER_LENGTH + _PRESENCE_BYTES]
    if _is_null(presence, 0):
        return None
    offset = F.CATALOG_ROW_HEADER_LENGTH + _PRESENCE_BYTES
    if offset + F.CATALOG_BIT_REGION_BYTES > len(row):
        return None
    bit_region = _U16(row, offset)[0]
    offset += F.CATALOG_BIT_REGION_BYTES
    if offset + 2 > len(row):
        return None
    object_type = _U16(row, offset)[0]
    applicable_table = object_type if object_type in (TABLE, INDEX, COLUMN, CONSTRAINT) else 0
    result = CatalogRow(object_type)
    values = result.values
    values["_bit_region"] = bit_region
    for bit_index, (name, _kind, _column_id, table_id) in enumerate(_BIT_FIELDS):
        if table_id == COMMON or table_id == applicable_table:
            values[name] = bool((bit_region >> bit_index) & 1)

    for name, kind, column_id, table_id in _FIXED_FIELDS:
        size = _FIXED_SIZE[kind]
        applicable = table_id == COMMON or table_id == applicable_table
        if applicable:
            if offset + size > len(row):
                return None
            if not _is_null(presence, column_id):
                if name == "SysObjectCedbInfo":
                    values["CedbInfoDbType"] = _U16(row, offset)[0]
                    values["CedbInfoOrdinal"] = _U16(row, offset + F.CEDB_INFO_ORDINAL_OFFSET)[0]
                elif size == 1:
                    values[name] = row[offset]
                elif size == 2:
                    values[name] = _U16(row, offset)[0]
                elif size == 4:
                    values[name] = _U32(row, offset)[0]
                else:
                    values[name] = _U64(row, offset)[0]
        offset += size

    var_count = len(_VAR_FIELDS)
    directory_length = F.VAR_DIRECTORY_ENTRY_LENGTH * var_count
    if _FIXED_REGION_END + directory_length > len(row):
        return None
    entries = struct.unpack_from("<%dH" % var_count, row, _FIXED_REGION_END)
    var_data = row[_FIXED_REGION_END + directory_length:]

    previous_end = 0
    for index, (name, kind, column_id, table_id) in enumerate(_VAR_FIELDS):
        if index == var_count - 1:
            end = len(var_data)
        else:
            end = entries[index + 1] & F.VAR_DIRECTORY_OFFSET_MASK
        applicable = table_id == COMMON or table_id == applicable_table
        if applicable and not _is_null(presence, column_id) and previous_end <= end <= len(var_data):
            chunk = var_data[previous_end:end]
            if kind == VAR_WCHAR:
                compressed = bool(entries[index] & F.VAR_DIRECTORY_COMPRESSED_FLAG)
                values[name] = _decode_name(chunk, compressed)
            else:
                values[name] = chunk
        previous_end = end
    return result


def collect_catalog_rows(storage: PageStorage, page_map: PageMap) -> List[bytes]:
    """Assemble every catalog record (following multi-page continuations)."""
    pages = heap_pages(storage, page_map, F.SYSTEM_CATALOG_ROOT_LOGICAL_ID)
    page_set = set(pages)
    rows_by_page = {p: page_rows(storage.page(p)) for p in pages}

    def target(slice_) -> Optional[int]:
        if slice_.continuation_page is None:
            return None
        physical = page_map.physical(slice_.continuation_page)
        return physical if physical in page_set else None

    continuation_targets = set()
    for page_number in pages:
        for s in rows_by_page[page_number]:
            t = target(s)
            if t is not None:
                continuation_targets.add((t, s.continuation_slot))

    records = []
    for page_number in pages:
        for s in rows_by_page[page_number]:
            if not s.is_first_fragment or (page_number, s.slot) in continuation_targets:
                continue
            parts = [s.data]
            next_page, next_slot, hops = target(s), s.continuation_slot, 0
            while next_page is not None and hops < F.MAX_ROW_CONTINUATION_HOPS:
                hops += 1
                for n in rows_by_page.get(next_page) or page_rows(storage.page(next_page)):
                    if n.slot == next_slot:
                        parts.append(n.data)
                        next_page, next_slot = target(n), n.continuation_slot
                        break
                else:
                    raise InvalidSdfError("catalog row continuation chain could not be fully resolved")
            if next_page is not None:
                raise InvalidSdfError("catalog row continuation chain exceeded maximum hop count")
            records.append(b"".join(parts))
    return records


def _column_type(code: int) -> ColumnType:
    if code <= 20 and code not in (2, 4, 6):
        return ColumnType(code)
    return ColumnType.UNKNOWN


@dataclass
class ColumnDef:
    name: str
    ordinal: int
    type: ColumnType
    declared_size: int
    precision: int
    scale: int
    db_type: int = 0
    nullable: Optional[bool] = None
    identity: bool = False
    default: Optional[str] = None

    @property
    def is_bit(self) -> bool:
        return self.type == ColumnType.BIT

    @property
    def is_var(self) -> bool:
        return self.type in (ColumnType.NVARCHAR, ColumnType.VARBINARY, ColumnType.NTEXT, ColumnType.IMAGE)

    @property
    def is_lob(self) -> bool:
        return self.type in (ColumnType.NTEXT, ColumnType.IMAGE)

    @property
    def size(self) -> int:
        """Declared size, normalised the way the engine reports it."""
        if self.type == ColumnType.BIT:
            return 1
        if self.type == ColumnType.NUMERIC:
            return (self.precision + 1) // 2 + 1
        return self.declared_size

    @property
    def fixed_size(self) -> int:
        t = self.type
        if self.is_bit or self.is_var:
            return 0
        if t == ColumnType.TINYINT:
            return 1
        if t == ColumnType.SMALLINT:
            return 2
        if t in (ColumnType.INT, ColumnType.REAL):
            return 4
        if t in (ColumnType.BIGINT, ColumnType.DATETIME, ColumnType.FLOAT, ColumnType.MONEY, ColumnType.ROWVERSION):
            return 8
        if t == ColumnType.UNIQUEIDENTIFIER:
            return 16
        if t == ColumnType.NUMERIC:
            return 19
        if t in (ColumnType.BINARY, ColumnType.NCHAR):
            return self.declared_size or 1
        return self.declared_size or 4


@dataclass
class IndexDef:
    name: str
    columns: List[str]
    unique: bool
    primary_key: bool = False


@dataclass
class ForeignKeyDef:
    name: str
    columns: List[str]
    ref_table: str
    ref_columns: List[str]
    on_delete: str = "NO ACTION"
    on_update: str = "NO ACTION"


@dataclass
class TableDef:
    name: str
    root_logical_id: int
    object_id: int = 0
    columns: List[ColumnDef] = field(default_factory=list)
    data_pages: List[int] = field(default_factory=list)
    indexes: List[IndexDef] = field(default_factory=list)
    foreign_keys: List[ForeignKeyDef] = field(default_factory=list)

    @property
    def primary_key(self) -> List[str]:
        for index in self.indexes:
            if index.primary_key:
                return index.columns
        return []


# Index / constraint keys: 20 bytes per key column; the low 12 bits of the
# first 16-bit word are the column ordinal.
_KEY_ENTRY_LENGTH = 20
_KEY_ORDINAL_MASK = 0x0FFF
# Referential actions use the OLE DB DBUPDELRULE numbering (0 is the only value
# observed in the sample files; the others are the documented OLE DB codes).
_RULES = {0: "NO ACTION", 1: "CASCADE", 2: "SET NULL", 3: "SET DEFAULT"}
_CONSTRAINT_PRIMARY_KEY = 0
_CONSTRAINT_FOREIGN_KEY = 2


def _key_columns(key: Optional[bytes], table: Optional[TableDef]) -> List[str]:
    if not key or table is None:
        return []
    by_ordinal = {c.ordinal: c.name for c in table.columns}
    names = []
    for offset in range(0, len(key) - 1, _KEY_ENTRY_LENGTH):
        ordinal = _U16(key, offset)[0] & _KEY_ORDINAL_MASK
        names.append(by_ordinal.get(ordinal, "#%d" % ordinal))
    return names


def _owner_object_id(storage: PageStorage, page_map: PageMap, table_page_id: int) -> int:
    physical = page_map.physical(table_page_id)
    if physical is None:
        return 0
    root = storage.page(physical)
    if page_type(root) != F.TABLE_ROOT_PAGE_TYPE:
        return owner_object_id(root)
    owner_page = _U32(root, F.TABLE_ROOT_OWNER_PAGE_ID_OFFSET)[0] & F.TABLE_ROOT_OWNER_PAGE_ID_MASK
    if not owner_page:
        return 0
    owner_physical = page_map.physical(owner_page)
    if owner_physical is None:
        return 0
    return owner_object_id(storage.page(owner_physical))


def build_tables(storage: PageStorage, page_map: PageMap) -> Dict[str, TableDef]:
    """Tables of the database, keyed by folded (case-insensitive) name."""
    tables: Dict[str, TableDef] = {}
    pending: List[Tuple[str, ColumnDef]] = []
    index_rows: List[CatalogRow] = []
    constraint_rows: List[CatalogRow] = []
    for raw in collect_catalog_rows(storage, page_map):
        row = decode_catalog_row(raw)
        if row is None:
            continue
        if row.object_type == INDEX:
            index_rows.append(row)
        elif row.object_type == CONSTRAINT:
            constraint_rows.append(row)
        elif row.object_type == TABLE:
            name = row.get("SysObjectName")
            page_id = row.get("SysTablePageId")
            if name is None or page_id is None or fold_name(name) in tables:
                continue
            tables[fold_name(name)] = TableDef(name, page_id, _owner_object_id(storage, page_map, page_id))
        elif row.object_type == COLUMN:
            owner = row.get("SysObjectOwner")
            name = row.get("SysObjectName")
            ordinal = row.get("SysObjectOrdinal")
            col_type = row.get("SysColumnType")
            col_size = row.get("SysColumnSize")
            if None in (owner, name, ordinal, col_type, col_size):
                continue
            pending.append((owner, ColumnDef(
                name=name,
                ordinal=ordinal,
                type=_column_type(col_type),
                declared_size=col_size,
                precision=row.get("SysColumnPrecision", 0),
                scale=row.get("SysColumnScale", 0),
                db_type=row.get("CedbInfoDbType", 0) & 0xFF,
                nullable=row.get("SysColumnNullable"),
                # Identity columns are the only ones with SysColumnAutoType 0
                # (and they are flagged non-writeable).
                identity=row.get("SysColumnAutoType") == 0,
                default=(row.get("SysColumnDefault") or "").strip() or None,
            )))
    for owner, column in pending:
        table = tables.get(fold_name(owner))
        if table is not None:
            table.columns.append(column)
    for table in tables.values():
        table.columns.sort(key=lambda c: c.ordinal)
        table.data_pages = heap_pages(storage, page_map, table.root_logical_id)
    _attach_constraints(tables, index_rows, constraint_rows)
    return tables


def _index_key(table_name, index_name):
    return (fold_name(table_name or ""), fold_name(index_name or ""))


def _attach_constraints(tables: Dict[str, TableDef], index_rows, constraint_rows) -> None:
    """Best-effort decoding of indexes, primary keys and foreign keys.

    ``tables`` is keyed by folded name; every name reference in the catalog
    is resolved without regard to case, as the engine does.
    """
    indexes: Dict[Tuple[str, str], IndexDef] = {}
    for row in index_rows:
        owner, name = row.get("SysObjectOwner"), row.get("SysObjectName")
        table = tables.get(fold_name(owner or ""))
        if table is None or name is None:
            continue
        index = IndexDef(name, _key_columns(row.get("SysIndexKey"), table), bool(row.get("SysIndexUnique")))
        indexes[_index_key(owner, name)] = index
        table.indexes.append(index)
    for row in constraint_rows:
        owner, name = row.get("SysObjectOwner"), row.get("SysObjectName")
        table = tables.get(fold_name(owner or ""))
        if table is None:
            continue
        kind = row.get("SysConstraintType")
        if kind == _CONSTRAINT_PRIMARY_KEY:
            index = indexes.get(_index_key(owner, row.get("SysConstraintIndex")))
            if index is not None:
                index.primary_key = True
                index.unique = True
        elif kind == _CONSTRAINT_FOREIGN_KEY:
            ref_table_name = row.get("SysConstraintTargetTable")
            ref_table = tables.get(fold_name(ref_table_name or ""))
            if ref_table is not None:
                ref_table_name = ref_table.name  # spelling used by the table itself
            ref_index = indexes.get(_index_key(ref_table_name, row.get("SysConstraintTargetIndex")))
            table.foreign_keys.append(ForeignKeyDef(
                name or "",
                _key_columns(row.get("SysConstraintKey"), table),
                ref_table_name or "",
                ref_index.columns if ref_index else [],
                _RULES.get(row.get("SysConstraintOnDelete"), "NO ACTION"),
                _RULES.get(row.get("SysConstraintOnUpdate"), "NO ACTION"),
            ))
    for table in tables.values():
        table.indexes.sort(key=lambda i: (not i.primary_key, i.name))
