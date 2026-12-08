"""Decoding of user-table records into Python values."""

from __future__ import annotations

import datetime as _dt
from collections import Counter
import struct
import uuid
from decimal import Decimal
from typing import Callable, Iterator

from . import _format as F
from ._catalog import ColumnDef, TableDef
from ._pages import PageMap, owner_object_id, page_rows, page_type, read_packed_slot, read_packed_slots
from ._storage import PageStorage
from .errors import InvalidSdfError
from .types import ColumnType

_U32 = struct.Struct("<I").unpack_from
_I32 = struct.Struct("<i").unpack_from
_I16 = struct.Struct("<h").unpack_from
_I64 = struct.Struct("<q").unpack_from
_F32 = struct.Struct("<f").unpack_from
_F64 = struct.Struct("<d").unpack_from
_DATETIME = struct.Struct("<Ii").unpack_from

_EPOCH = _dt.datetime(1900, 1, 1)


def decode_text(data: bytes, compressed: bool) -> str:
    """Text is UTF-16LE, or one byte per character (code points 0-255) when compressed."""
    if compressed:
        return data.decode("latin-1")
    return data[: len(data) // 2 * 2].decode("utf-16-le", errors="replace")


# --- fixed-size value decoders --------------------------------------------------

def _dec_int(b, o):
    return _I32(b, o)[0]


def _dec_smallint(b, o):
    return _I16(b, o)[0]


def _dec_tinyint(b, o):
    return b[o]


def _dec_bigint(b, o):
    return _I64(b, o)[0]


def _dec_real(b, o):
    return _F32(b, o)[0]


def _dec_float(b, o):
    return _F64(b, o)[0]


def _dec_money(b, o):
    return Decimal(_I64(b, o)[0]).scaleb(-4)


def _dec_datetime(b, o):
    ticks, days = _DATETIME(b, o)  # 1/300 s since midnight, days since 1900-01-01
    ms = (ticks * 10 + 1) // 3
    try:
        return _EPOCH + _dt.timedelta(days=days, milliseconds=ms)
    except OverflowError:
        raise InvalidSdfError("datetime value out of range (days=%d, ticks=%d)" % (days, ticks)) from None


def _dec_guid(b, o):
    return uuid.UUID(bytes_le=bytes(b[o:o + 16]))


def _dec_numeric(b, o):
    scale = b[o + 1]
    sign = b[o + 2]
    magnitude = int.from_bytes(b[o + 3:o + 19], "little")
    digits = tuple(int(c) for c in str(magnitude))
    return Decimal((0 if sign == 1 else 1, digits, -scale))


def _make_bytes_decoder(size):
    return lambda b, o: bytes(b[o:o + size])


def _make_nchar_decoder(size):
    return lambda b, o: decode_text(b[o:o + size], False)


def _fixed_decoder(column: ColumnDef) -> Callable:
    t = column.type
    size = column.fixed_size
    if t == ColumnType.INT:
        return _dec_int
    if t == ColumnType.DATETIME:
        return _dec_datetime
    if t == ColumnType.MONEY:
        return _dec_money
    if t == ColumnType.REAL:
        return _dec_real
    if t == ColumnType.FLOAT:
        return _dec_float
    if t == ColumnType.UNIQUEIDENTIFIER:
        return _dec_guid
    if t == ColumnType.NUMERIC:
        return _dec_numeric
    if t == ColumnType.TINYINT:
        return _dec_tinyint
    if t == ColumnType.SMALLINT:
        return _dec_smallint
    if t == ColumnType.BIGINT:
        return _dec_bigint
    if t == ColumnType.NCHAR:
        return _make_nchar_decoder(size)
    return _make_bytes_decoder(size)


# --- large values -----------------------------------------------------------------

class Lob:
    """A lazily read ``ntext`` or ``image`` value.

    Returned by row iteration when ``lazy_lobs=True``. ``read()`` gives the
    whole value (``str`` for ntext, ``bytes`` for image); ``chunks()``
    yields the raw bytes page by page without loading everything.
    """

    __slots__ = ("_storage", "_pages", "_inline", "length", "is_text", "_compressed")

    def __init__(self, storage, pages, inline, length, is_text, compressed):
        self._storage = storage
        self._pages = pages
        self._inline = inline
        self.length = length
        self.is_text = is_text
        self._compressed = compressed

    def __len__(self) -> int:
        return self.length

    @property
    def chunk_count(self) -> int:
        """Number of chunks :meth:`chunks` yields (pages of the value, or 0/1 when stored inline)."""
        if self._pages is None:
            return 1 if self._inline else 0
        return len(self._pages)

    def chunks(self) -> Iterator[bytes]:
        if self._pages is None:
            if self._inline:
                yield self._inline
            return
        remaining = self.length
        for physical in self._pages:
            payload = self._storage.page(physical)[F.LOB_PAGE_HEADER_LENGTH:]
            take = min(len(payload), remaining)
            yield payload[:take]
            remaining -= take

    def read_bytes(self) -> bytes:
        return b"".join(self.chunks())

    def read(self):
        data = self.read_bytes()
        return decode_text(data, self._compressed) if self.is_text else data

    def __repr__(self) -> str:
        kind = "ntext" if self.is_text else "image"
        return "<Lob %s, %d bytes>" % (kind, self.length)


def resolve_lob(storage: PageStorage, page_map: PageMap, chunk: bytes, is_text: bool, compressed: bool) -> Lob:
    if not chunk:
        return Lob(storage, None, b"", 0, is_text, compressed)
    if len(chunk) < F.LOB_VALUE_HEADER_LENGTH:
        raise LobError({"length": -1, "pages_needed": 0, "pages_found": 0, "mode": "truncated header",
                        "tail_bytes": len(chunk)})
    length = _U32(chunk, 0)[0]
    tail = chunk[F.LOB_VALUE_HEADER_LENGTH:]
    if length <= F.LV_INLINE_THRESHOLD:
        if len(tail) < length:
            raise LobError({"length": length, "pages_needed": 0, "pages_found": 0, "mode": "truncated inline",
                            "tail_bytes": len(tail)})
        inline = bytes(tail[:length])
        return Lob(storage, None, inline, len(inline), is_text, compressed)

    pages_needed = -(-length // F.LOB_BYTES_PER_PAGE)
    if length <= F.LV_SINGLE_LEVEL_THRESHOLD:
        logical_ids = read_packed_slots(tail, 0, min(pages_needed, F.LV_SLOTS_PER_PAGE))
    else:
        # Two levels: the value holds the id(s) of LV map pages listing the data pages.
        map_count = -(-pages_needed // F.LV_SLOTS_PER_MAP_PAGE)
        logical_ids = []
        for map_logical in read_packed_slots(tail, 0, map_count):
            map_physical = page_map.physical(map_logical)
            if map_physical is None:
                break
            map_page = storage.page(map_physical)
            if page_type(map_page) != F.LV_MAP_PAGE_TYPE:
                break
            wanted = min(pages_needed - len(logical_ids), F.LV_SLOTS_PER_MAP_PAGE)
            logical_ids.extend(read_packed_slots(map_page, F.LOB_PAGE_HEADER_LENGTH, wanted))

    pages = []
    for logical in logical_ids:
        physical = page_map.physical(logical)
        if physical is None:
            break
        pages.append(physical)
    if len(pages) != pages_needed:
        raise LobError(_lob_diagnostics(storage, page_map, length, pages_needed, tail, logical_ids, pages))
    return Lob(storage, pages, None, length, is_text, compressed)


class LobError(InvalidSdfError):
    """A large value whose page chain could not be resolved; ``details`` is structural only."""

    def __init__(self, details: dict):
        super().__init__("LOB value could not be read (%s, %d bytes, %d/%d pages found)"
                         % (details["mode"], details["length"], details["pages_found"], details["pages_needed"]))
        self.details = details


def _page_summary(storage: PageStorage, page_map: PageMap, logical: int) -> dict:
    physical = page_map.physical(logical)
    info = {"logical": logical, "physical": physical}
    if physical is not None:
        page = storage.page(physical)
        info["type"] = "0x%02x" % page_type(page)
        info["header"] = page[:F.LOB_PAGE_HEADER_LENGTH].hex()  # page header only, never payload
        if page_type(page) == F.LV_MAP_PAGE_TYPE:  # map pages hold page ids, not user data
            info["slots@16"] = [read_packed_slot(page, F.LOB_PAGE_HEADER_LENGTH, i) for i in range(12)]
    return info


def _lob_diagnostics(storage, page_map, length, pages_needed, tail, logical_ids, pages) -> dict:
    """Structural description of an unresolved LOB (page numbers and types only, no content)."""
    raw_slots = [read_packed_slot(tail, 0, i) for i in range(min(93, len(tail) // 8 * 3))]
    first_slots = raw_slots[:8]
    details = {
        "length": length,
        "pages_needed": pages_needed,
        "pages_found": len(pages),
        "mode": "single-level" if length <= F.LV_SINGLE_LEVEL_THRESHOLD else "multi-level",
        "tail_bytes": len(tail),
        "tail_slots": first_slots,
        "tail_slot_count_before_terminator": len(read_packed_slots(tail, 0, 93)),
        "logical_ids_read": len(logical_ids),
        "page_map_size": len(page_map._map),
        "page_map_max_logical": max(page_map._map) if page_map._map else None,
        "file_pages": storage.page_count,
    }
    if len(pages) < len(logical_ids):
        details["first_unmapped_logical"] = logical_ids[len(pages)]
    details["referenced_pages"] = [_page_summary(storage, page_map, s) for s in first_slots[:3] if s and s != F.LV_NULL_SLOT]
    return details



# --- record decoding -----------------------------------------------------------------

class RowDecoder:
    """Precomputes the record layout of one table and decodes its records."""

    def __init__(self, table: TableDef, storage: PageStorage, page_map: PageMap):
        self.table = table
        self._storage = storage
        self._page_map = page_map
        columns = table.columns
        self.names = [c.name for c in columns]
        self._count = len(columns)
        self._layouts: dict = {}
        # "raise" (default) or "null": unreadable LOBs become None and are logged in lob_errors
        self.on_lob_error = "raise"
        self.lob_errors: list = []
        self.stats: Counter = Counter()

    def _layout(self, record_columns: int):
        """Record layout for records written when the table had ``record_columns`` columns.

        The first 16 bits of every record hold the number of columns it was
        written with: rows inserted before an ``ALTER TABLE ... ADD`` are
        shorter and simply lack the newer columns (which read as NULL).
        """
        layout = self._layouts.get(record_columns)
        if layout is None:
            cols = [(i, c) for i, c in enumerate(self.table.columns) if c.ordinal < record_columns]
            bits = [(i, c.ordinal) for i, c in cols if c.is_bit]
            layout = (
                (record_columns + 7) // 8,
                [(i, c.ordinal, c.fixed_size, _fixed_decoder(c)) for i, c in cols if not c.is_bit and not c.is_var],
                bits,
                (len(bits) + 7) // 8,
                [(i, c.ordinal, c.is_lob, c.type) for i, c in cols if c.is_var],
            )
            self._layouts[record_columns] = layout
        return layout

    def decode(self, record: bytes, lazy_lobs: bool = False) -> list:
        values: list = [None] * self._count
        size = len(record)
        record_columns = record[0] | (record[1] << 8) if size >= 2 else 0
        if not 0 < record_columns <= self._count:
            record_columns = self._count
        presence_bytes, fixed_columns, bit_columns, bit_bytes, var_columns = self._layout(record_columns)
        offset = F.ROW_INTERNAL_HEADER_LENGTH
        presence = record[offset:offset + presence_bytes] if offset + presence_bytes <= size else b""
        offset += presence_bytes
        bit_region = record[offset:offset + bit_bytes] if offset + bit_bytes <= size else b""
        offset += bit_bytes
        n_presence = len(presence)

        def is_null(ordinal: int) -> bool:
            byte_index = ordinal >> 3
            return byte_index < n_presence and bool((presence[byte_index] >> (ordinal & 7)) & 1)

        for index, ordinal, width, decoder in fixed_columns:
            if not is_null(ordinal):
                if offset + width <= size:
                    values[index] = decoder(record, offset)
                else:
                    self.stats["fixed value outside the record (truncated row?)"] += 1
            offset += width

        for bit_index, (index, ordinal) in enumerate(bit_columns):
            if not is_null(ordinal):
                byte_index = bit_index >> 3
                if byte_index < len(bit_region):
                    values[index] = bool((bit_region[byte_index] >> (bit_index & 7)) & 1)

        if var_columns and not all(is_null(v[1]) for v in var_columns):
            directory_length = F.VAR_DIRECTORY_ENTRY_LENGTH * len(var_columns)
            if offset + directory_length <= size:
                entries = struct.unpack_from("<%dH" % len(var_columns), record, offset)
                var_data = record[offset + directory_length:]
                n = len(var_columns)
                for k, (index, ordinal, is_lob, col_type) in enumerate(var_columns):
                    if is_null(ordinal):
                        continue
                    entry = entries[k]
                    start = entry & F.VAR_DIRECTORY_OFFSET_MASK
                    end = (entries[k + 1] & F.VAR_DIRECTORY_OFFSET_MASK) if k + 1 < n else len(var_data)
                    if not start <= end <= len(var_data):
                        self.stats["variable value outside the record (truncated row?)"] += 1
                        continue
                    chunk = var_data[start:end]
                    compressed = bool(entry & F.VAR_DIRECTORY_COMPRESSED_FLAG)
                    if is_lob:
                        try:
                            lob = resolve_lob(self._storage, self._page_map, chunk,
                                              col_type == ColumnType.NTEXT, compressed)
                        except LobError as e:
                            e.details["record_bytes"] = size
                            e.details["table"] = self.table.name
                            e.details["column"] = self.names[index]
                            if self.on_lob_error == "raise":
                                raise
                            self.lob_errors.append(e.details)
                            continue
                        values[index] = lob if lazy_lobs else lob.read()
                    elif col_type in (ColumnType.NVARCHAR, ColumnType.NCHAR):
                        values[index] = decode_text(chunk, compressed)
                    else:
                        values[index] = bytes(chunk)
        return values


def iter_records(storage: PageStorage, page_map: PageMap, table: TableDef, stats=None) -> Iterator[bytes]:
    """Yield the raw bytes of every row of ``table`` (multi-page rows reassembled).

    ``stats`` (a ``collections.Counter``) receives structural counters about
    multi-page rows: how many were followed, and why a continuation was
    rejected when it was.
    """
    for physical in table.data_pages:
        page = storage.page(physical)
        expected_owner = owner_object_id(page)
        rows = page_rows(page)
        for first in rows:
            if not first.is_first_fragment:
                continue
            yield _assemble(storage, page_map, expected_owner, first, stats)


def _find_slot(storage: PageStorage, physical: int, slot: int):
    for s in page_rows(storage.page(physical)):
        if s.slot == slot:
            return s
    return None


def _assemble(storage: PageStorage, page_map: PageMap, expected_owner: int, first, stats=None) -> bytes:
    if first.continuation_page is None:
        return first.data

    def count(key: str) -> None:
        if stats is not None:
            stats[key] += 1

    def follow(s):
        """Return the next fragment of the chain, or None when ``s`` is the last one."""
        if s.continuation_page is None:
            return None
        physical = page_map.physical(s.continuation_page)
        if physical is None:
            count("continuation rejected: logical page not mapped")
            return None
        page = storage.page(physical)
        problem = None
        # The high nibble is the page type; the low nibble holds flags
        # (data pages flagged 0x41 are common in real files).
        if page_type(page) & 0xF0 != F.DATA_PAGE_TYPE:
            problem = "page type 0x%02x" % page_type(page)
        elif owner_object_id(page) != expected_owner:
            problem = "owner %d instead of %d" % (owner_object_id(page), expected_owner)
        fragment = _find_slot(storage, physical, s.continuation_slot)
        if problem is None:
            if fragment is None:
                raise InvalidSdfError("row continuation chain could not be fully resolved")
            count("continuation followed")
            return fragment
        # The reference implementation stops here and silently truncates the row.
        # Follow anyway when the target slot really is a continuation fragment.
        if fragment is not None and not fragment.is_first_fragment:
            count("continuation followed despite " + problem)
            return fragment
        count("continuation rejected: " + problem + (", slot missing" if fragment is None else ", slot is a row start"))
        return None

    parts = [first.data]
    fragment = follow(first)
    hops = 0
    while fragment is not None:
        hops += 1
        if hops > F.MAX_ROW_CONTINUATION_HOPS:
            raise InvalidSdfError("row continuation chain exceeded maximum hop count")
        parts.append(fragment.data)
        fragment = follow(fragment)
    return b"".join(parts)
